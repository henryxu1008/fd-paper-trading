"""FastAPI dependencies for authentication and per-request sessions."""

import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from ..config import get_settings
from ..persistence.base import Database
from ..persistence.models import User
from ..persistence.repositories import ApiTokenRepository, UserRepository
from .security import (
    TokenError,
    decode_access_token,
    hash_api_token,
    looks_like_api_token,
)

_AUTH_HEADER = "Authorization"


async def get_session(request: Request) -> AsyncSession:
    """Yield a session from the app-level ``Database`` and close it after."""
    db: Database = request.app.state.db
    async with db.session_factory() as session:
        yield session


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get(_AUTH_HEADER, "")
    if header.startswith("Bearer "):
        return header[len("Bearer ") :].strip()
    return None


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    """Resolve the requesting user from a JWT or API token.

    Accepts either a JWT access token or a long-lived API token in the
    ``Authorization: Bearer <token>`` header. Returns ``401`` otherwise.
    """
    return await resolve_user(request, session)


async def resolve_user(request: Request, session: AsyncSession, *, identity_only: bool = False) -> User:
    """Share authentication across full account reads and lightweight command principals."""
    token = _bearer_token(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user: User | None = None

    if looks_like_api_token(token):
        user = await _user_from_api_token(session, token)
    else:
        user = await user_from_jwt(session, token, request, identity_only=identity_only)

    if user is None or not user.is_active:
        raise invalid_credentials()
    return user


def invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def jwt_identity(token: str, instance: uuid.UUID | None) -> tuple[uuid.UUID, uuid.UUID | None] | None:
    if not isinstance(token, str):
        return None
    try:
        payload = decode_access_token(token)
        user_id = uuid.UUID(payload["sub"])
        sid = uuid.UUID(payload["sid"]) if instance else None
    except (TokenError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return user_id, sid


class RequestIdentity:
    """Verify one HTTP bearer across a single await, never a database grant.

    JOSE validates time claims in integral UTC seconds. If the wait crosses
    a second (in either direction), validate again with the current signer.
    No token or decision is shared between requests or stream frames.
    """

    __slots__ = ("_request", "_second", "_instance", "_signer", "_token", "identity")

    def __init__(self, request: Request):
        self._request = request
        self._token = _bearer_token(request)
        self._instance = request.app.state.exchange_instance
        settings = get_settings()
        self._signer = settings.jwt_algorithm, settings.jwt_secret
        self._second = int(time.time())
        self.identity = jwt_identity(self._token, self._instance)

    def valid(self, request: Request) -> bool:
        if (request is not self._request or not self.identity or request.app.state.exchange_instance != self._instance
                or _bearer_token(request) != self._token):
            return False
        settings = get_settings()
        if self._signer != (settings.jwt_algorithm, settings.jwt_secret) or self._second != int(time.time()):
            return jwt_identity(self._token, self._instance) == self.identity
        return True


async def user_from_jwt(session: AsyncSession, token: str, connection: HTTPConnection, *,
                        identity_only: bool = False) -> User | None:
    instance = getattr(connection.app.state, "exchange_instance", None)
    identity = jwt_identity(token, instance)
    if identity is None:
        return None
    user_id, sid = identity
    if sid is not None:
        from ..paper_exchange.access import session_user

        user = await session_user(session, instance, user_id, sid, identity_only=identity_only,
                                  touch=not getattr(connection.app.state, "exchange_replica", False))
        if user is not None:
            connection.state.exchange_session_id = sid
        return user
    return await UserRepository(session).get_by_id(user_id)


async def _user_from_api_token(session: AsyncSession, token: str) -> User | None:
    repo = ApiTokenRepository(session)
    stored = await repo.get_by_hash(hash_api_token(token))
    if stored is None or stored.revoked_at is not None:
        return None
    # last_used_at is only a diagnostics field; rewrite it at most every
    # N minutes so high-frequency API-token traffic isn't a write per request.
    last = stored.last_used_at
    # SQLite drops the tzinfo on storage, so a stored value can come back
    # naive; normalize before comparing with the aware clock.
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if last is None or datetime.now(timezone.utc) - last > timedelta(
        minutes=get_settings().api_token_touch_minutes
    ):
        await repo.touch(stored)
    return await UserRepository(session).get_by_id(stored.user_id)


def require_user(user: User = Depends(get_current_user)) -> User:
    """Convenience alias for routes that only need an authenticated user."""
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Require an admin user (403 otherwise)."""
    if not user.is_admin:
        from ..api.errors import APIError

        raise APIError("forbidden", "Admin access required", 403)
    return user
