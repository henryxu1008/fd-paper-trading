"""Developer keys belong only to this practice database, never to the general API."""

import secrets
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String, UniqueConstraint, func, select, update
from sqlalchemy.orm import Mapped, mapped_column

from ..api.errors import APIError
from ..auth.security import hash_api_token
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access
from .catalogue import DAY
from .service import Exchange

MAX_KEYS = 5
PREFIX = "fdp_"


class DeveloperKey(ExchangeBase):
    __tablename__ = "exchange_developer_keys"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id"),
        CheckConstraint("scope IN ('read', 'trade')"),
        CheckConstraint("expires_at > created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    request_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(48))
    scope: Mapped[str] = mapped_column(String(8))
    prefix: Mapped[str] = mapped_column(String(12))
    digest: Mapped[str] = mapped_column(String(80), unique=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    revoked_at: Mapped[int | None] = mapped_column(BigInteger)


def summary(key: DeveloperKey) -> dict:
    return {
        "id": str(key.id), "name": key.name, "prefix": key.prefix, "scope": key.scope,
        "created_at": key.created_at, "expires_at": key.expires_at, "revoked_at": key.revoked_at,
    }


def _active(now):
    return DeveloperKey.revoked_at.is_(None) & (DeveloperKey.expires_at > now)


async def listing(db, owner) -> dict:
    now = access.now()
    keys = await db.scalars(
        select(DeveloperKey).where(DeveloperKey.user_id == owner.id)
        .order_by(_active(now).desc(), DeveloperKey.created_at.desc(), DeveloperKey.id.desc()).limit(30)
    )
    return {"keys": [summary(key) for key in keys], "limit": MAX_KEYS, "now": now}


async def issue(db, request, owner, data) -> dict:
    # The interactive principal holds the owner lock, serializing creation,
    # idempotency and the active limit even across concurrent browser tabs.
    previous = await db.scalar(select(DeveloperKey).where(
        DeveloperKey.user_id == owner.id, DeveloperKey.request_id == data.request_id,
    ))
    if previous:
        days = (previous.expires_at - previous.created_at) // DAY
        if (previous.name, previous.scope, days) != (data.name, data.scope, data.days):
            raise APIError("idempotency_conflict", "Request ID already used for a different key", 409)
        return {"key": summary(previous), "secret": None, "replayed": True}

    now = access.now()
    count = await db.scalar(select(func.count()).select_from(DeveloperKey).where(
        DeveloperKey.user_id == owner.id, _active(now),
    ))
    if count >= MAX_KEYS:
        raise APIError("developer_limit", "Revoke an existing developer key first", 409)
    secret = PREFIX + secrets.token_urlsafe(32)
    key = DeveloperKey(user_id=owner.id, request_id=data.request_id, name=data.name, scope=data.scope,
                       prefix=secret[:12], digest=hash_api_token(secret), created_at=now,
                       expires_at=now + data.days * DAY)
    db.add(key)
    access.record(db, owner, request, "developer_create")
    await db.commit()
    return {"key": summary(key), "secret": secret, "replayed": False}


async def revoke(db, request, owner, key_id) -> dict:
    key = await db.scalar(select(DeveloperKey).where(
        DeveloperKey.user_id == owner.id, DeveloperKey.id == key_id,
    ))
    if not key:
        raise APIError("not_found", "Developer key not found", 404)
    if key.revoked_at is None:
        key.revoked_at = access.now()
        access.record(db, owner, request, "developer_revoke")
        await db.commit()
    return summary(key)


async def revoke_all(db, uid):
    await db.execute(update(DeveloperKey).where(
        DeveloperKey.user_id == uid, DeveloperKey.revoked_at.is_(None),
    ).values(revoked_at=access.now()))


async def authorize(db, state, token: str, *, write: bool) -> Exchange:
    invalid = APIError("unauthorized", "A valid practice developer key is required", 401)
    if not token.startswith(PREFIX) or len(token) != len(PREFIX) + 43:
        raise invalid
    identity = await db.execute(select(DeveloperKey.id, DeveloperKey.user_id).where(
        DeveloperKey.digest == hash_api_token(token), _active(access.now()),
    ))
    match = identity.one_or_none()
    if not match:
        raise invalid
    key_id, uid = match
    if not state.developer_limiter.allow(key_id) or not state.developer_owner_limiter.allow(uid):
        raise APIError("rate_limited", "Too many developer requests", 429)

    # All changes of credentials and account status lock the user first. After
    # waiting for this shared lock recheck the grant under READ COMMITTED. Keep
    # the lock until the read finishes or the wallet command commits.
    active = await db.scalar(select(User.is_active).where(User.id == uid).with_for_update(read=True))
    scope = await db.scalar(select(DeveloperKey.scope).where(
        DeveloperKey.id == key_id, DeveloperKey.user_id == uid, _active(access.now()),
    ))
    if not active or not scope:
        raise invalid
    if write and scope != "trade":
        raise APIError("forbidden", "This key cannot trade", 403)
    if write:
        access.check_order_quota(state, uid)
    return Exchange(db, uid, state.exchange_clock, state.exchange_tape)
