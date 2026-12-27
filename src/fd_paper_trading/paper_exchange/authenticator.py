"""Opt-in authenticator on the loopback exchange. The caller holds the user lock."""

import secrets
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Request
from passlib.exc import TokenError
from passlib.totp import TOTP
from sqlalchemy import BigInteger, ForeignKey, String
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..auth.security import hash_api_token
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, account_lifecycle


class Authenticator(ExchangeBase):
    __tablename__ = "exchange_authenticators"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    sealed_seed: Mapped[bytes]
    pending_session: Mapped[UUID | None]
    pending_until: Mapped[int | None] = mapped_column(BigInteger)
    last_counter: Mapped[int | None] = mapped_column(BigInteger)
    backup_digests: Mapped[list[str]] = mapped_column(ARRAY(String(80)), default=list)

    @property
    def enabled(self) -> bool:
        return self.last_counter is not None


def _unavailable() -> APIError:
    return APIError("factor_unavailable", "Authenticator key unavailable. Use a backup code.", 503)


def _box(request: Request) -> Fernet:
    key = request.app.state.exchange_factor_key
    if not key:
        raise _unavailable()
    try:
        return Fernet(key)
    except (TypeError, ValueError):
        raise _unavailable() from None


def _verify_totp(request: Request, factor: Authenticator, code: str) -> None:
    try:
        payload = _box(request).decrypt(factor.sealed_seed)
    except InvalidToken:
        raise _unavailable() from None
    # Include the account in the authenticated payload so seeds cannot be swapped.
    if not payload.startswith(factor.user_id.bytes):
        raise _unavailable()
    otp = TOTP(payload[16:], format="raw")
    try:
        match = otp.match(code, time=access.now(), last_counter=factor.last_counter)
    except TokenError:
        raise APIError("invalid_factor", "Invalid or already used code", 403) from None
    factor.last_counter = match.counter


def _verify(db: AsyncSession, request: Request, user: User, factor: Authenticator, code: str) -> None:
    normalized = code.strip().replace("-", "").replace(" ", "")
    if len(normalized) == 6 and normalized.isascii() and normalized.isdigit():
        _verify_totp(request, factor, normalized)
        return
    if len(normalized) == 20 and normalized.isascii():
        digest = hash_api_token(normalized.upper())
        remaining = [d for d in factor.backup_digests if not secrets.compare_digest(d, digest)]
        if len(remaining) != len(factor.backup_digests):
            factor.backup_digests = remaining
            access.record(db, user, request, "backup_used")
            return
    raise APIError("invalid_factor", "Invalid or already used code", 403)


def _backups(factor: Authenticator) -> list[str]:
    raw = [secrets.token_hex(10).upper() for _ in range(8)]
    factor.backup_digests = [hash_api_token(code) for code in raw]
    return ["-".join(code[i:i + 5] for i in range(0, 20, 5)) for code in raw]


async def login(db: AsyncSession, request: Request, user: User, code: str | None) -> None:
    """Consume a factor in the transaction which issues the authenticated session."""
    factor = await db.get(Authenticator, user.id)
    if factor and factor.enabled:
        if not code:
            raise APIError("factor_required", "Enter an authenticator or backup code", 403)
        _verify(db, request, user, factor, code)


async def start(db: AsyncSession, request: Request, user: User) -> dict:
    factor = await db.get(Authenticator, user.id)
    if factor and factor.enabled:
        raise APIError("factor_changed", "Authenticator already enabled", 409)
    otp = TOTP.new()
    if not factor:
        factor = Authenticator(user_id=user.id)
        db.add(factor)
    factor.sealed_seed = _box(request).encrypt(user.id.bytes + otp.key)
    factor.pending_session = request.state.exchange_session_id
    factor.pending_until = access.now() + 300
    issuer = "FD Paper Public" if request.app.state.public_quotes else "FD Paper Local"
    label = user.email.replace(":", "_") if len(user.email) <= 100 else str(user.id)
    uri = otp.to_uri(label=label, issuer=issuer)
    await db.commit()
    return {"secret": otp.base32_key, "uri": uri}


async def enable(db: AsyncSession, request: Request, user: User, code: str) -> dict:
    access.limit(request, user.id)
    factor = await db.get(Authenticator, user.id)
    if (not factor or factor.enabled or factor.pending_session != request.state.exchange_session_id
            or not factor.pending_until or factor.pending_until <= access.now()):
        raise APIError("enrollment_expired", "Setup expired. Start again.", 409)
    _verify_totp(request, factor, code)
    factor.pending_session = factor.pending_until = None
    codes = _backups(factor)
    await account_lifecycle.revoke_all(db, user.id, keep_session=request.state.exchange_session_id)
    access.record(db, user, request, "authenticator_enabled")
    await db.commit()
    return {"codes": codes}


async def manage(db: AsyncSession, request: Request, user: User, code: str, *, disable: bool) -> dict:
    factor = await db.get(Authenticator, user.id)
    if not factor or not factor.enabled:
        raise APIError("factor_changed", "Authenticator not enabled", 409)
    _verify(db, request, user, factor, code)
    if disable:
        await db.delete(factor)
        result = {}
    else:
        result = {"codes": _backups(factor)}
    await account_lifecycle.revoke_all(db, user.id, keep_session=request.state.exchange_session_id)
    access.record(db, user, request, "authenticator_disabled" if disable else "backups_replaced")
    await db.commit()
    return result
