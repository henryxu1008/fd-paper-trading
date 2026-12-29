"""Revocable sessions and privileged operations for one local paper venue."""

import asyncio
import time
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import BigInteger, ForeignKey, Numeric, String, UniqueConstraint, bindparam, delete, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Bundle, Mapped, aliased, joinedload, lazyload, load_only, mapped_column, raiseload

from ..errors import APIError
from ..auth.security import verify_password
from ..config import get_settings
from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from .models import Wallet


def check_order_quota(state, uid: UUID) -> None:
    """Both session and key routes consume the same bucket on the venue event loop."""
    if not state.exchange_limiter.allow(uid):
        raise APIError("rate_limited", "Too many order requests", 429)


def now() -> int:
    # Never use a replay or market clock for credential expiry.
    return int(time.time())


class Login(ExchangeBase):
    __tablename__ = "exchange_sessions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), index=True)
    instance: Mapped[UUID]
    device: Mapped[str] = mapped_column(String(60))
    created_at: Mapped[int] = mapped_column(BigInteger)
    last_seen: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)


class Recovery(ExchangeBase):
    __tablename__ = "exchange_recovery"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    digest: Mapped[str] = mapped_column(String(80))


class SecurityEvent(ExchangeBase):
    __tablename__ = "exchange_security_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), index=True)
    action: Mapped[str] = mapped_column(String(40))
    device: Mapped[str] = mapped_column(String(60))
    time: Mapped[int] = mapped_column(BigInteger, default=now)


class AdminAudit(ExchangeBase):
    __tablename__ = "exchange_audit"
    __table_args__ = (UniqueConstraint("actor", "request_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(default=uuid4)
    actor: Mapped[str] = mapped_column(String(320))
    target: Mapped[str] = mapped_column(String(320))
    action: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(String(200))
    # Normalized governance changes only, never a password or entire request.
    intent: Mapped[dict | None] = mapped_column(JSONB)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(30, 8))
    time: Mapped[int] = mapped_column(BigInteger, default=now)


def device(request: Request) -> str:
    # Display hints only. Never store the raw client header or use it as identity.
    ua = request.headers.get("user-agent", "")
    browser = next((name for hint, name in (
        ("Edg", "Edge"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"),
        ("Chrome", "Chrome"), ("CriOS", "Chrome"), ("Safari", "Safari"),
    ) if hint in ua), "Client")
    platform = next((name for name in (
        "Android", "iPhone", "iPad", "Windows", "Macintosh", "Linux",
    ) if name in ua), "")
    return f"{browser} / {platform}" if platform else browser


def limit(request: Request, key: UUID) -> None:
    if not request.app.state.access_limiter.allow(key):
        raise APIError("rate_limited", "Too many attempts. Try again later.", 429)


def record(db: AsyncSession, user: User, request: Request, action: str) -> None:
    db.add(SecurityEvent(user_id=user.id, action=action, device=device(request)))


def live(instance: UUID):
    # Resolve the wall clock when the driver executes, after pool admission.
    return Login.instance == instance, Login.expires_at > bindparam("checked_at", callable_=lambda: now(), unique=True)


def _session(instance: UUID, uid: UUID, sid: UUID):
    return Login.id == sid, Login.user_id == uid, *live(instance)


async def valid(db: AsyncSession, instance: UUID, uid: UUID, sid: UUID) -> bool:
    """Recheck a grant without touching activity or committing the caller's transaction."""
    return await db.scalar(select(Login.id).where(*_session(instance, uid, sid))) is not None


async def stream_grants(db, instance, identities, *, touch):
    """Resolve one frame's grants without retaining credentials or positive decisions."""
    requested = set(identities)

    async def read():
        query = (
            select(Login.user_id, Login.id, Login.last_seen, Login.expires_at)
            .join(User, User.id == Login.user_id)
            .where(Login.id.in_({sid for _, sid in requested}), *live(instance), User.is_active)
        )
        if lease := db.info.get("replica_lease"):
            from .supervision import CHECK_LEASE

            # Verify ownership and the writer lease within one read snapshot.
            # A former leader's sessions cannot outlive the last heartbeat poll.
            query = query.where(CHECK_LEASE.bindparams(lease=lease).scalar_subquery())
        rows = await db.execute(query)
        return {(uid, sid): (seen, expiry) for uid, sid, seen, expiry in rows if (uid, sid) in requested}

    grants = await read()
    at = now()
    due = [sid for (_, sid), (seen, _) in grants.items() if seen <= at - 60]
    if touch and due:
        await db.execute(update(Login).where(Login.id.in_(due), *live(instance),
                                             Login.last_seen <= at - 60).values(last_seen=at))
        await db.commit()
        # Another transaction may have revoked a login while the update waited.
        grants = await read()
    at = now()
    return [grants.get(identity, (0, 0))[1] > at for identity in identities]


# Reuse SQL expression trees only. Grants, expiry and active-user state
# are always read from PostgreSQL, including the refresh after a touch.
_SESSION = (
    select(User, Login.last_seen, Login.expires_at).join(Login, Login.user_id == User.id)
    .options(joinedload(User.group), raiseload("*")).execution_options(populate_existing=True)
    .where(*_session(bindparam("venue"), bindparam("owner"), bindparam("grant")))
)
_IDENTITY = _SESSION.options(load_only(User.id, User.is_active, User.group_id, raiseload=True))


# Under contention, take a nonblocking lock on this login's wallet in
# the same round trip. The touch and wallet predicates use the same
# timestamp, so we never wait for a login update holding a wallet.
_activity = bindparam("activity", callable_=lambda: now(), type_=BigInteger)
_due = _activity - 60


def _wallet_query(*, reading):
    candidate = select(Wallet).where(
        Wallet.user_id == Login.user_id, User.is_active,
        Login.last_seen > _due,
    ).correlate(Login, User).with_for_update(read=reading, skip_locked=True).lateral()
    # These endpoints consume the owner ID, and the read additionally displays
    # the profile header. No group or relationship data enters a trading command.
    columns = (User.email, User.created_at, User.is_admin) if reading else ()
    principal = Bundle("principal", User.id, User.is_active, *columns)
    return (select(principal, Login.last_seen, Login.expires_at, aliased(Wallet, candidate))
            .join_from(User, Login, Login.user_id == User.id).outerjoin_from(Login, candidate, true())
            .where(*_session(bindparam("venue"), bindparam("owner"), bindparam("grant")))
            .execution_options(populate_existing=True))


_ORDER = _wallet_query(reading=False)
_PORTFOLIO = _wallet_query(reading=True)

# PostgreSQL executes a modifying CTE even when none of its rows are
# consumed. The SELECT sees the original last_seen. Never grant a wallet
# on the basis of this write. A touch must commit before a fresh check.
_due_touch = (Login.__table__.update().where(
    *_session(bindparam("venue"), bindparam("owner"), bindparam("grant")),
    Login.last_seen <= _due,
).values(last_seen=_activity).cte("refresh_activity"))
_ADMIT = _ORDER.add_cte(_due_touch).add_columns(_activity.label("at_check"))

# Many logins become due in the same burst. Bind the clocks and identities at
# execution, so the conditional update is compiled once across all owners.
_TOUCH = (Login.__table__.update()
          .where(*_session(bindparam("venue"), bindparam("owner"), bindparam("grant")),
                 Login.last_seen == bindparam("previous_activity"))
          .values(last_seen=bindparam("touched_at", callable_=lambda: now())))


async def session_user(db: AsyncSession, instance: UUID, uid: UUID, sid: UUID, *,
                       touch=True, identity_only=False) -> User | None:
    """Read the live session, owner and group limits in the same statement."""
    row = await _session_row(db, instance, uid, sid, _IDENTITY if identity_only else _SESSION, touch)
    return row[0] if row else None


async def trading_owner(db, instance, uid, sid, *, reading=False):
    row = await _session_row(db, instance, uid, sid, _PORTFOLIO if reading else _ORDER, True,
                             probe=None if reading else _ADMIT)
    return (row[0], row[3]) if row and row[0].is_active else None


async def _session_row(db, instance, uid, sid, query, touch, *, probe=None):
    args = {"venue": instance, "owner": uid, "grant": sid}
    row = (await db.execute(query if probe is None else probe, args)).one_or_none()
    if row is None or row[2] <= now():
        return None
    last = row[1]
    refreshed = probe is not None and last <= row.at_check - 60
    if not refreshed and (not touch or last > now() - 60):
        return row
    if len(row) > 3 and row[3] is not None:
        # A minute boundary elapsed while receiving the result. Release
        # the wallet before touching the session and re-reading the grant.
        await db.commit()
    if not refreshed:
        await db.execute(_TOUCH, dict(args, previous_activity=last))
    await db.commit()
    # The session can be revoked or another tab can touch it while waiting.
    # Re-read both the session and its owner with a fresh expiry check.
    row = (await db.execute(query, args)).one_or_none()
    return row if row and row[2] > now() else None


async def locked_user(db: AsyncSession, uid: UUID) -> User | None:
    return await db.scalar(select(User).options(lazyload("*")).where(User.id == uid)
                           .with_for_update().execution_options(populate_existing=True))


async def issue(db: AsyncSession, user: User, request: Request) -> UUID:
    # Caller holds the user lock. Prune credentials from prior server processes
    # (the local launcher generates a new signing key on each start).
    instance = request.app.state.exchange_instance
    ts = now()
    await db.execute(delete(Login).where(
        Login.user_id == user.id, (Login.instance != instance) | (Login.expires_at <= ts)
    ))
    sid = uuid4()
    db.add(Login(id=sid, instance=instance, user_id=user.id, device=device(request),
                 created_at=ts, last_seen=ts, expires_at=ts + get_settings().jwt_expiry_minutes * 60))
    record(db, user, request, "login")
    await db.commit()
    return sid


async def interactive(db: AsyncSession, user: User, request: Request) -> User:
    sid = getattr(request.state, "exchange_session_id", None)
    if not sid:
        raise APIError("forbidden", "Sign in with an interactive session", 403)
    fresh = await locked_user(db, user.id)
    if not fresh or not fresh.is_active or not await valid(db, request.app.state.exchange_instance, user.id, sid):
        raise APIError("unauthorized", "Session expired", 401)
    return fresh


async def confirm(request: Request, user: User, password: str, *, emergency=False) -> None:
    if emergency:
        if not request.app.state.halt_limiter.allow(user.id):
            raise APIError("rate_limited", "Too many attempts. Try again later.", 429)
    else:
        limit(request, user.id)
    if not await asyncio.to_thread(verify_password, password, user.password_hash):
        raise APIError("incorrect_password", "Incorrect current password", 403)
