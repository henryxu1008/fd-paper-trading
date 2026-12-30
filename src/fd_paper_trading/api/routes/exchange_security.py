"""Local profile security. Secrets never appear in URLs, events or audit records."""

import asyncio
import secrets
from typing import Annotated
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...auth.security import hash_api_token, hash_exchange_password
from ...paper_exchange import access, account_lifecycle, authenticator
from ...paper_exchange.access import Login, Recovery, SecurityEvent
from ...persistence.models import User
from ..errors import APIError


async def private(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/exchange/security", tags=["local account security"], dependencies=[Depends(private)])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[User, Depends(get_current_user)]


async def session_owner(request: Request, db: DB, user: Principal) -> User:
    return await access.interactive(db, user, request)


Owner = Annotated[User, Depends(session_owner)]
NewPassword = Annotated[str, Field(min_length=12, max_length=128)]


class Verify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128, repr=False)


class PasswordChange(Verify):
    new_password: NewPassword


class SetupCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False)


class FactorChange(Verify):
    code: str = Field(min_length=1, max_length=64, repr=False)


class Recover(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1, max_length=320)
    code: str = Field(min_length=1, max_length=128, repr=False)
    new_password: NewPassword = Field(repr=False)


@router.get("")
async def overview(request: Request, db: DB, user: Owner) -> dict:
    trial_flags = {}
    if settings := getattr(request.app.state, "trial", None):
        from ...paper_exchange.trial import email_verified
        trial_flags = {"email_verified": await email_verified(db, user.id), "email_delivery": settings.mode != "local"}
    factor = await db.get(authenticator.Authenticator, user.id)
    enabled = bool(factor and factor.enabled)
    sessions = await db.scalars(select(Login).where(
        Login.user_id == user.id, *access.live(request.app.state.exchange_instance)
    ).order_by(Login.last_seen.desc(), Login.id))
    events = await db.scalars(select(SecurityEvent).where(
        SecurityEvent.user_id == user.id
    ).order_by(SecurityEvent.id.desc()).limit(30))
    return {
        **trial_flags,
        "sessions": [
            {"id": str(item.id), "current": item.id == request.state.exchange_session_id,
             "device": item.device, "created_at": item.created_at, "last_seen": item.last_seen,
             "expires_at": item.expires_at} for item in sessions
        ],
        "recovery_enabled": await db.get(Recovery, user.id) is not None,
        "authenticator_enabled": enabled,
        "backup_count": len(factor.backup_digests) if enabled else 0,
        "events": [{"action": e.action, "time": e.time, "device": e.device} for e in events],
    }


@router.post("/authenticator/start")
async def enrollment(data: Verify, request: Request, db: DB, user: Owner) -> dict:
    await access.confirm(request, user, data.current_password)
    return await authenticator.start(db, request, user)


@router.post("/authenticator/enable")
async def activate(data: SetupCode, request: Request, db: DB, user: Owner) -> dict:
    return await authenticator.enable(db, request, user, data.code)


@router.post("/authenticator/backups")
async def new_backups(data: FactorChange, request: Request, db: DB, user: Owner) -> dict:
    await access.confirm(request, user, data.current_password)
    return await authenticator.manage(db, request, user, data.code, disable=False)


@router.post("/authenticator/disable", status_code=204)
async def deactivate(data: FactorChange, request: Request, db: DB, user: Owner) -> None:
    await access.confirm(request, user, data.current_password)
    await authenticator.manage(db, request, user, data.code, disable=True)


@router.post("/logout", status_code=204)
async def logout(request: Request, db: DB, user: Owner) -> None:
    await db.execute(delete(Login).where(Login.id == request.state.exchange_session_id, Login.user_id == user.id))
    access.record(db, user, request, "logout")
    await db.commit()


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, request: Request, db: DB, user: Owner) -> None:
    result = await db.execute(delete(Login).where(
        Login.user_id == user.id, Login.id == session_id, Login.id != request.state.exchange_session_id,
        *access.live(request.app.state.exchange_instance),
    ))
    if not result.rowcount:
        raise APIError("session_not_found", "Other session not found", 404)
    access.record(db, user, request, "session_revoked")
    await db.commit()


@router.post("/revoke-others", status_code=204)
async def revoke_others(request: Request, db: DB, user: Owner) -> None:
    await db.execute(delete(Login).where(Login.user_id == user.id, Login.id != request.state.exchange_session_id))
    access.record(db, user, request, "others_revoked")
    await db.commit()


async def replace_password(request: Request, db: AsyncSession, user: User, password: str, event: str) -> None:
    user.password_hash = await asyncio.to_thread(hash_exchange_password, password)
    await account_lifecycle.revoke_all(db, user.id, clear_recovery=True)
    access.record(db, user, request, event)
    await db.commit()


@router.post("/password", status_code=204)
async def password_change(data: PasswordChange, request: Request, db: DB, user: Owner) -> None:
    await access.confirm(request, user, data.current_password)
    if data.current_password == data.new_password:
        raise APIError("same_password", "Use a different password")
    await replace_password(request, db, user, data.new_password, "password_changed")


@router.post("/recovery")
async def generate_code(data: Verify, request: Request, db: DB, user: Owner) -> dict:
    await access.confirm(request, user, data.current_password)
    code = secrets.token_urlsafe(32)
    await db.merge(Recovery(user_id=user.id, digest=hash_api_token(code)))
    access.record(db, user, request, "recovery_created")
    await db.commit()
    return {"code": code}


@router.post("/recover", status_code=204)
async def recover(data: Recover, request: Request, db: DB) -> None:
    access.limit(request, uuid5(NAMESPACE_URL, "recover:" + data.email))
    uid = await db.scalar(select(User.id).where(User.email == data.email))
    user = await access.locked_user(db, uid) if uid else None
    recovery = await db.get(Recovery, uid) if user and user.is_active else None
    if not recovery or not secrets.compare_digest(recovery.digest, hash_api_token(data.code)):
        raise APIError("invalid_recovery", "Invalid account or recovery code")
    await replace_password(request, db, user, data.new_password, "password_recovered")
