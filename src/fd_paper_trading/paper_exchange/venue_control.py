"""Explicit production permissions and order records, separate from all practice balances."""
import hashlib
import json
import os
from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, String, select, text
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import acceptance, access, recovery_gate, venue_accounts
from .connections import SandboxOrder
from .demo_records import latest as demo_result
from .execution import TERMINAL
from .venue_client import VenueError

UNCERTAIN = ("submitting", "unknown", "cancel_pending")
MAX_AGE = 120
DENIED = ("auth", "permissions", "restricted")


class Control(ExchangeBase):
    __tablename__ = "exchange_venue_controls"
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    permit: Mapped[str | None] = mapped_column(String(64))
    keys_version: Mapped[str | None] = mapped_column(String(64))
    keys_checked_at: Mapped[int | None] = mapped_column(BigInteger)
    epoch: Mapped[UUID] = mapped_column(default=uuid4)
    halted: Mapped[bool] = mapped_column(default=False)


class VenueAudit(ExchangeBase):
    __tablename__ = "exchange_venue_audit"
    __table_args__ = (Index("ix_venue_audit_owner", "owner", "binding", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    binding: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(60))
    at: Mapped[int] = mapped_column(BigInteger, default=access.now)
    request_id: Mapped[UUID | None]
    diagnosis: Mapped[dict | None] = mapped_column(JSONB)


class VenueOrder(ExchangeBase):
    __tablename__ = "exchange_venue_orders"
    __table_args__ = (Index("ix_venue_order_day", "owner", "binding", "created_at"),)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    binding: Mapped[str] = mapped_column(String(64))
    plan_id: Mapped[UUID | None] = mapped_column(index=True)
    client_id: Mapped[str] = mapped_column(String(32), unique=True)
    venue_order_id: Mapped[str | None] = mapped_column(String(64))
    fields: Mapped[dict] = mapped_column(JSONB)
    routing: Mapped[dict | None] = mapped_column(JSONB)
    notional: Mapped[Decimal] = mapped_column(Numeric(38, 8))
    status: Mapped[str] = mapped_column(String(16))
    filled: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[int] = mapped_column(BigInteger)
    busy_until: Mapped[int] = mapped_column(BigInteger, default=0)
    # Every worker lease needs a new fence. A no-op read must not expire
    # the terms being reviewed in a user's confirmation dialog.
    revision: Mapped[int] = mapped_column(BigInteger, default=0)
    review_revision: Mapped[int | None] = mapped_column(BigInteger)

    @property
    def terms_version(self):
        return self.revision if self.review_revision is None else self.review_revision

    def links(self):
        return {key: value for key, value in (self.routing or {}).items()
                if key in ("group_id", "member", "peer", "pending", "amended")}

    def public(self):
        return {**self.fields, **self.links(), "revision": self.terms_version,
                "reserved_notional": format(self.notional, ".8f"),
                "request_id": self.request_id, "client_id": self.client_id,
                "venue_order_id": self.venue_order_id, "plan_id": self.plan_id, "filled": self.filled,
                "status": self.status, "created_at": self.created_at}


class Plan(ExchangeBase):
    __tablename__ = "exchange_venue_plans"
    __table_args__ = (
        Index("uq_venue_plan_active", "owner", "binding", "source_id",
              unique=True, postgresql_where=text("status <> 'exited'")),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    binding: Mapped[str] = mapped_column(String(64))
    source_id: Mapped[UUID]
    epoch: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(12))
    symbol: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12))
    budget: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    inventory_floor: Mapped[Decimal | None] = mapped_column(Numeric(52, 24))
    source_release: Mapped[UUID | None]
    grant_id: Mapped[UUID] = mapped_column(server_default=text("gen_random_uuid()"))
    used: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=0)
    cursor: Mapped[int] = mapped_column(BigInteger)


_REFUSALS = frozenset((
    "stale", "disabled", "limit", "conflict", "unavailable", "auth", "permissions", "restricted",
    "unsupported", "risk", "unconfirmed", "rejected",
))
_RISKS = frozenset((
    "daily", "gross", "drawdown", "pending", "auto", "order_count", "membership", "uncertain",
    "stale", "no_accounts", "circuit", "recovery", "unpriced", "margin",
))


def risk_codes(error):
    return sorted(_RISKS.intersection(error.risks)) if error.code in ("limit", "risk") else []


def audit(db, account, action, request_id=None, *, refusal=None):
    # Store only local categorical evidence with the transaction that blocked
    # execution. Never persist an exception message, upstream payload or key.
    diagnosis = None
    if refusal:
        diagnosis = dict(reason=refusal.code if refusal.code in _REFUSALS else "no_evidence",
                         risks=risk_codes(refusal))
    db.add(VenueAudit(owner=account.owner, binding=account.binding, action=action, request_id=request_id,
                      at=access.now(), diagnosis=diagnosis))


def revoke(db, ctl):
    # Change the epoch as well as the permit. Re-arming never resumes an old plan.
    ctl.permit, ctl.epoch = None, uuid4()
    ctl.keys_version, ctl.keys_checked_at = None, None
    audit(db, ctl, "revoke")


async def invalidate_access(db, a):
    """Called with the owner locked. A delayed failure cannot revoke a replacement key."""
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    if not ctl or not (ctl.permit or ctl.keys_checked_at):
        return
    try:
        current = target(a.owner, a.id)
    except VenueError:
        return
    if current == a:
        revoke(db, ctl)
        audit(db, a, "keys_failed")


@asynccontextmanager
async def guard_identity(db, a):
    """For remote checks outside a transaction. Transport failures do not imply revocation."""
    try:
        yield
    except VenueError as error:
        if error.code in DENIED:
            await access.locked_user(db, a.owner)
            await invalidate_access(db, a)
            await db.commit()
        raise


async def disarm(db, a):
    """Withdraw local execution consent without issuing any remote command."""
    ctl = await db.get(Control, (a.owner, a.binding))
    if ctl:
        revoke(db, ctl)
        await db.commit()


async def revoke_authorizations(db, uid):
    """The same owner lock protects password resets, order reservation and re-arming."""
    for ctl in await db.scalars(select(Control).where(Control.owner == uid)):
        revoke(db, ctl)


def target(uid, name):
    for a in venue_accounts.accounts(uid):
        if a.id == name:
            return a
    raise VenueError("not_found")


def scoped(model, a):
    return select(model).where(model.owner == a.owner, model.binding == a.binding)


def execution_enabled(state):
    # The local application must never inherit production access from .env alone.
    return os.getenv("FD_VENUE_EXECUTION") == "1" and state.settings.live_production_enabled and state.public_quotes


def operator(state):
    return execution_enabled(state) and not state.settings.live_kill_switch


def permit(state, a):
    # A new server process, credentials, alias, limits or permissions require a new arm.
    return hashlib.sha256(json.dumps([
        str(state.exchange_instance), str(getattr(getattr(state, "exchange_runtime", None), "lease", None)),
        str(a.owner), a.binding, a.id, a.key_id(), a.key_id(write=True),
        str(a.max_order), str(a.max_daily), a.max_leverage, a.allow_auto, a.allow_swap, a.private_stream,
    ]).encode()).hexdigest()


def review_id(state, a, control):
    """Pin a browser confirmation to the exact binding, policy and activation it displayed."""
    epoch = control.epoch if control else None
    return hashlib.sha256(f"review:{permit(state, a)}:{epoch}".encode()).hexdigest()


def armed(state, a, control):
    return bool(control and not control.halted and a.can_write and state.public_quotes
                and operator(state) and control.permit == permit(state, a))


def fresh(snapshot):
    return bool(snapshot and snapshot.get("complete") and snapshot.get("matched")
                and 0 <= access.now() - (snapshot.get("synced_at") or 0) <= MAX_AGE)


async def rehearsed(db, a):
    if a.venue == "okx":
        proof = await demo_result(db, a.owner)
        return bool(proof and proof["site"] == a.site and proof["result"] == "passed")
    return bool(await db.scalar(select(SandboxOrder.client_id).where(
        SandboxOrder.user_id == a.owner, SandboxOrder.venue == a.venue,
        SandboxOrder.status.in_(("filled", "canceled")), SandboxOrder.venue_order_id.is_not(None),
    ).limit(1)))


async def verify(a, write):
    client = a.client(write=write)
    if await client.identity(write=write) != a.uid:
        raise VenueError("permissions")
    return client


def checked_at(state, a, ctl):
    if (ctl and ctl.keys_checked_at and ctl.keys_version == permit(state, a)
            and 0 <= access.now() - ctl.keys_checked_at <= MAX_AGE):
        return ctl.keys_checked_at
    return None


async def check_keys(db, state, a, session_id):
    """Verify configured UIDs and scopes via GET only. Never grant execution."""
    from .venue_orders import relock

    if not state.public_quotes or not a.has_reader or (a.trade_requested and not a.has_key_pair):
        raise VenueError("disabled")
    ctl = await db.get(Control, (a.owner, a.binding))
    if not ctl:
        ctl = Control(owner=a.owner, binding=a.binding)
        db.add(ctl)
    attempt = uuid4().hex
    checked_permit = permit(state, a)
    ctl.keys_version, ctl.keys_checked_at = attempt, None
    audit(db, a, "check_keys")
    await db.commit()
    started = access.now()
    failure = None
    try:
        await verify(a, False)
        if a.trade_requested:
            await verify(a, True)
    except VenueError as exc:
        failure = exc
    await relock(db, state, a, session_id)
    await db.refresh(ctl)
    if ctl.keys_version != attempt or permit(state, a) != checked_permit:
        raise VenueError("conflict")
    if not failure and not 0 <= access.now() - started <= MAX_AGE:
        failure = VenueError("stale")
    if failure and ctl.permit and failure.code in DENIED:
        revoke(db, ctl)
    ctl.keys_version = None if failure else checked_permit
    ctl.keys_checked_at = None if failure else started
    audit(db, a, "keys_failed" if failure else "keys_verified")
    await db.commit()
    if failure:
        raise failure


def require_fresh_stream(state, a):
    if a.private_stream:
        from .venue_streams import live_status

        if live_status(state, a)["phase"] != "live":
            raise VenueError("stale")


async def ready(db, state, a, *, reduce=False):
    if await recovery_gate.held(db, a):
        raise VenueError("unconfirmed")
    if not a.can_write or not operator(state) or not state.public_quotes:
        raise VenueError("disabled")
    snapshot = await venue_accounts.latest(db, a)
    if not reduce:
        if not await rehearsed(db, a):
            raise VenueError("unconfirmed")
        if not fresh(snapshot):
            raise VenueError("stale")
        uncertain = scoped(VenueOrder, a).where(VenueOrder.status.in_(UNCERTAIN)).limit(1)
        if await db.scalar(uncertain):
            raise VenueError("unconfirmed")
        require_fresh_stream(state, a)
    if not snapshot:
        raise VenueError("stale")
    return snapshot


async def set_control(db, state, a, activate, *, reviewed=None):
    # Caller holds the owner lock. Revocation must work even with a stale snapshot.
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    if activate:
        if review_id(state, a, ctl) != reviewed:
            raise VenueError("conflict")
        # A permission lookup, a balance read or the commit can outlive a lease.
        # Never mint a fresh permit for an earlier browser confirmation.
        approved = permit(state, a)
    if not ctl:
        ctl = Control(owner=a.owner, binding=a.binding)
        db.add(ctl)
    if activate:
        await ready(db, state, a)
        if armed(state, a, ctl):
            return
        if ctl.halted and await db.scalar(scoped(VenueOrder, a).where(VenueOrder.status.not_in(TERMINAL)).limit(1)):
            raise VenueError("unconfirmed")
        if a.managed and not checked_at(state, a, ctl):
            raise VenueError("permissions")
        if permit(state, a) != approved:
            raise VenueError("conflict")
        ctl.permit = approved
    else:
        ctl.permit = None
        ctl.keys_version, ctl.keys_checked_at = None, None
    ctl.halted = not activate
    ctl.epoch = uuid4()
    audit(db, a, "arm" if activate else "halt")
    await db.commit()


def manual_evidence():
    """Compatibility for the original two manual checklist items."""
    return acceptance.legacy(acceptance.read(), access.now())
