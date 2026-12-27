"""Revocable sessions and privileged operations for one local paper venue."""

import asyncio
import time
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import BigInteger, ForeignKey, Numeric, String, UniqueConstraint, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, joinedload, lazyload, mapped_column, raiseload

from ..errors import APIError
from ..auth.security import verify_password
from ..config import get_settings
from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User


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
    return (Login.instance == instance, Login.expires_at > now())


def _session(instance: UUID, uid: UUID, sid: UUID):
    return Login.id == sid, Login.user_id == uid, *live(instance)


async def valid(db: AsyncSession, instance: UUID, uid: UUID, sid: UUID) -> bool:
    """Recheck a grant without touching activity or committing the caller's transaction."""
    return await db.scalar(select(Login.id).where(*_session(instance, uid, sid))) is not None


async def session_user(db: AsyncSession, instance: UUID, uid: UUID, sid: UUID) -> User | None:
    """Read the live session, owner and group limits in the same statement."""
    # Only the initial check can commit a touch. Never load classic accounts,
    # strategies or API token collections on an exchange HTTP/WS request.
    query = (select(User, Login.last_seen).join(Login, Login.user_id == User.id)
             .options(joinedload(User.group), raiseload("*")).execution_options(populate_existing=True))
    row = (await db.execute(query.where(*_session(instance, uid, sid)))).one_or_none()
    if row is None:
        return None
    user, last = row
    if last > now() - 60:
        return user
    await db.execute(update(Login).where(*_session(instance, uid, sid), Login.last_seen == last)
                     .values(last_seen=now()))
    await db.commit()
    # The session can be revoked or another tab can touch it while waiting.
    # Re-read both the session and its owner with a fresh expiry check.
    return await db.scalar(query.where(*_session(instance, uid, sid)))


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
