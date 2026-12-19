"""Signed, ordered notifications from the existing local exchange journal."""

import asyncio
import base64
import json
import secrets
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import BigInteger, ForeignKey, Index, String, UniqueConstraint, or_, select, text, update
from sqlalchemy.orm import Mapped, mapped_column
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from ..api.errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access
from .models import Entry, Wallet

# One event per account per cycle. Delivery never holds a database connection.
BATCH = 4
BACKOFF = (2, 10, 60, 300)
LEASE_SECONDS = 30


class Subscription(ExchangeBase):
    __tablename__ = "exchange_webhooks"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id"),
        Index("ix_exchange_active_webhook", "user_id", unique=True,
              postgresql_where=text("sealed IS NOT NULL")),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    request_id: Mapped[UUID]
    sealed: Mapped[bytes | None]
    created_at: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    delivered: Mapped[int] = mapped_column(BigInteger, default=0)
    failed: Mapped[int] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt: Mapped[int | None] = mapped_column(BigInteger)
    last_status: Mapped[int | None]
    last_event_id: Mapped[str | None] = mapped_column(String(64))
    last_event_at: Mapped[int | None] = mapped_column(BigInteger)
    lease: Mapped[UUID | None]
    lease_until: Mapped[int | None] = mapped_column(BigInteger)


def endpoint(state) -> str:
    # A caller cannot make the venue probe arbitrary services, ports or paths.
    port = 39482 if state.public_quotes else 39481
    return f"http://127.0.0.1:{port}/webhook"


def box(state) -> Fernet | None:
    try:
        return Fernet(state.exchange_factor_key) if state.exchange_factor_key else None
    except (TypeError, ValueError):
        return None


def _binding(hook):
    return b"exchange-webhook/v1:" + hook.user_id.bytes + hook.id.bytes


def signer(hook, cipher):
    if not cipher:
        raise InvalidToken
    binding = _binding(hook)
    payload = cipher.decrypt(hook.sealed)
    if not payload.startswith(binding):
        raise InvalidToken
    return Webhook(payload[len(binding):].decode("ascii"))


def snapshot(hook, state):
    return {
        "id": str(hook.id), "created_at": hook.created_at, "url": endpoint(state),
        "delivered": hook.delivered, "failed": hook.failed, "attempts": hook.attempts,
        "next_attempt": hook.next_attempt, "last_status": hook.last_status,
        "last_event_id": hook.last_event_id, "last_event_at": hook.last_event_at,
    }


async def current(db, uid):
    return await db.scalar(select(Subscription).where(
        Subscription.user_id == uid, Subscription.sealed.is_not(None),
    ))


async def create(db, request, owner, data):
    state = request.app.state
    if data.url != endpoint(state):
        raise APIError("invalid_endpoint", "Use the venue's dedicated loopback receiver", 422)
    cipher = box(state)
    if not cipher:
        raise APIError("unavailable", "Configure the local venue key before subscribing", 503)
    # Owner already holds the user's row lock. Take the wallet lock in the same
    # order as enrollment so a concurrent fill is unambiguously before or after.
    existing = await db.scalar(select(Subscription.id).where(
        Subscription.user_id == owner.id, or_(Subscription.request_id == data.request_id,
                                             Subscription.sealed.is_not(None)),
    ))
    if existing:
        raise APIError("conflict", "Subscription exists or request ID already used", 409)
    cursor = await db.scalar(select(Wallet.sequence).where(Wallet.user_id == owner.id).with_for_update())
    hook = Subscription(id=uuid4(), user_id=owner.id, request_id=data.request_id,
                        cursor=cursor or 0, created_at=access.now())
    secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    hook.sealed = cipher.encrypt(_binding(hook) + secret.encode("ascii"))
    db.add(hook)
    access.record(db, owner, request, "webhook_create")
    await db.flush()
    info = snapshot(hook, state)
    await db.commit()
    return {"webhook": info, "secret": secret}


async def revoke_all(db, uid):
    # Keep the request receipt to stop a delayed retry re-enrolling the user.
    await db.execute(update(Subscription).where(
        Subscription.user_id == uid, Subscription.sealed.is_not(None),
    ).values(sealed=None, lease=None, lease_until=None, next_attempt=None))


async def revoke(db, request, owner, hook_id):
    hook = await db.scalar(select(Subscription).where(
        Subscription.id == hook_id, Subscription.user_id == owner.id,
    ))
    if not hook:
        raise APIError("not_found", "Subscription not found", 404)
    if hook.sealed is not None:
        await revoke_all(db, owner.id)
        access.record(db, owner, request, "webhook_revoke")
        await db.commit()
    return {"revoked": True}


async def _claim(state):
    now = access.now()
    async with state.db.session_factory.begin() as db:
        hooks = await db.scalars(
            select(Subscription)
            .join(Wallet, Wallet.user_id == Subscription.user_id)
            .join(User, User.id == Subscription.user_id)
            .where(
                Subscription.sealed.is_not(None), User.is_active,
                Subscription.cursor < Wallet.sequence,
                or_(Subscription.lease_until.is_(None), Subscription.lease_until <= now),
                or_(Subscription.next_attempt.is_(None), Subscription.next_attempt <= now),
            )
            .order_by(Subscription.last_event_at.asc().nulls_first(), Subscription.id)
            .limit(BATCH).with_for_update(of=Subscription, skip_locked=True)
        )
        claimed = []
        for hook in hooks:
            hook.lease = uuid4()
            hook.lease_until = now + LEASE_SECONDS
            claimed.append((hook.id, hook.lease))
    return claimed


def _event(hook, entry, source):
    # The journal and sequence are durable. Never serialize arbitrary order
    # fields, account credentials, balances, personal data or administrator text.
    details = entry.detail or {}
    event_id = f"{hook.id}.{entry.sequence}"
    payload = {
        "id": event_id, "type": "ledger.entry", "source": source,
        "data": {
            "sequence": entry.sequence, "kind": entry.kind, "occurred_at": entry.occurred_at,
            "trade_id": str(entry.trade_id) if entry.trade_id else None,
            "symbol": details.get("symbol"), "product": details.get("product"), "side": details.get("side"),
        },
    }
    return event_id, json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def _live(ident, lease):
    return (
        Subscription.id == ident, Subscription.lease == lease, Subscription.lease_until > access.now(),
        Subscription.sealed.is_not(None), User.is_active,
    )


async def _post(state, ident, lease, key, event_id, body):
    # Never follow a redirect or inherit a proxy, cookies or authorization from
    # another subscription. A receiver may stream indefinitely. Only use status.
    url = endpoint(state)
    async with asyncio.timeout(4), httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=2,
    ) as client:
        challenge = secrets.token_urlsafe(32)
        # An unverified listener must not see the subscription ID or sequence.
        async with client.stream("OPTIONS", url, headers={"webhook-challenge": challenge}) as response:
            proof = response.headers.get("webhook-challenge-response", "")
            if response.status_code != 204 or not proof.isascii():
                return None
            key.verify_endpoint_verification_response(challenge, proof)
        # The receiver can take seconds to answer. Recheck the grant after the
        # challenge and release the DB connection before writing event bytes.
        async with state.db.session_factory() as db:
            if not await db.scalar(select(Subscription.id).join(
                User, User.id == Subscription.user_id,
            ).where(*_live(ident, lease))):
                return None
        timestamp = access.now()
        headers = {
            "content-type": "application/json", "webhook-id": event_id, "webhook-timestamp": str(timestamp),
            "webhook-signature": key.sign(event_id, datetime.fromtimestamp(timestamp, UTC), body),
        }
        async with client.stream("POST", url, content=body, headers=headers) as response:
            return response.status_code


async def _finish(state, ident, lease, event_id, status, *, blocked=False):
    async with state.db.session_factory.begin() as db:
        hook = await db.scalar(select(Subscription).where(
            Subscription.id == ident, Subscription.lease == lease, Subscription.sealed.is_not(None)
        ).with_for_update())
        if not hook:
            # The user revoked this hook or a new lease recovered it.
            return
        hook.lease = hook.lease_until = None
        now = access.now()
        if blocked:
            # A missing key or journal entry needs operator attention. Do not
            # count this as a receiver attempt or advance past an unread event.
            hook.next_attempt = now + BACKOFF[-1]
            return
        hook.last_status, hook.last_event_id, hook.last_event_at = status, event_id, now
        if status and 200 <= status < 300:
            hook.delivered += 1
        elif hook.attempts < len(BACKOFF):
            hook.next_attempt = now + BACKOFF[hook.attempts]
            hook.attempts += 1
            return
        else:
            hook.failed += 1
        hook.cursor += 1
        hook.attempts, hook.next_attempt = 0, None


async def _deliver(state, ident, lease):
    # A role change or password reset may have revoked the hook after claim.
    async with state.db.session_factory() as db:
        hook = await db.scalar(select(Subscription).join(User, User.id == Subscription.user_id).where(
            *_live(ident, lease),
        ))
        if not hook:
            return True
        entry = await db.get(Entry, (hook.user_id, hook.cursor + 1))
    try:
        if not entry:
            raise InvalidToken
        key = signer(hook, box(state))
    except (ValueError, InvalidToken):
        await _finish(state, ident, lease, None, None, blocked=True)
        return False
    event_id, body = _event(hook, entry, state.exchange_tape.name)
    try:
        status = await _post(state, ident, lease, key, event_id, body)
    except (httpx.HTTPError, TimeoutError, WebhookVerificationError):
        status = None
    await _finish(state, ident, lease, event_id, status)
    return status is not None and 200 <= status < 300


async def sweep(state) -> tuple[int, int]:
    """Single scheduler step. A crash leaves a short lease and the same next event ID."""
    claimed = await _claim(state)
    results = await asyncio.gather(*(_deliver(state, *claim) for claim in claimed), return_exceptions=True)
    return len(claimed), sum(result is not True for result in results)
