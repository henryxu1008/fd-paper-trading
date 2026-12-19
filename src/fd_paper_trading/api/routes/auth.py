"""Auth and API-token endpoints: /api/v1/auth/* and /api/v1/tokens/*."""

import asyncio
import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...auth.schemas import (
    ApiTokenCreate,
    ApiTokenOut,
    TokenResponse,
    UserLogin,
    UserOut,
    UserRegister,
)
from ...auth.security import (
    create_access_token,
    generate_api_token,
    hash_exchange_password,
    hash_password,
    verify_password,
)
from ...config import get_settings
from ...persistence.models import DEFAULT_GROUP_ID, User
from ...persistence.repositories import (
    ApiTokenRepository,
    UserGroupRepository,
    UserRepository,
)
from ..errors import APIError

router = APIRouter(tags=["auth"])


def _admin_emails() -> set[str]:
    raw = get_settings().fd_admin_emails or ""
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


@router.post("/auth/register", response_model=UserOut, status_code=201)
async def register(
    request: Request,
    payload: UserRegister,
    session: AsyncSession = Depends(get_session),
) -> User:
    repo = UserRepository(session)
    if await repo.get_by_email(payload.email) is not None:
        raise APIError("email_exists", "A user with this email already exists", 409)
    exchange = hasattr(request.app.state, "exchange_instance")
    hashed = await asyncio.to_thread(hash_exchange_password if exchange else hash_password, payload.password)
    try:
        user = await repo.create(payload.email, hashed)
    except IntegrityError:
        await session.rollback()
        if await repo.get_by_email(payload.email) is not None:
            raise APIError("email_exists", "A user with this email already exists", 409) from None
        raise
    # Promote to admin if the email is in FD_ADMIN_EMAILS (design D7).
    if not exchange and payload.email.lower() in _admin_emails():
        user.is_admin = True
    if payload.referral_code:
        if not exchange:
            raise APIError("invalid_referral", "Invites are for the local exchange only")
        from ...paper_exchange.community import accept_invite

        await accept_invite(session, user, payload.referral_code)
    # Assign the seeded default group if it exists (prod); in tests the group
    # is absent and group_config falls back to DEFAULT_GROUP_CONFIG.
    group = await UserGroupRepository(session).get_by_id(DEFAULT_GROUP_ID)
    if group is not None:
        user.group_id = group.id
    await session.commit()
    return user


@router.post("/auth/login", response_model=TokenResponse)
async def login(
    request: Request,
    response: Response,
    payload: UserLogin,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    user = await UserRepository(session).get_by_email(payload.email)
    exchange = hasattr(request.app.state, "exchange_instance")
    if exchange:
        from ...paper_exchange import access

        access.limit(request, uuid.uuid5(uuid.NAMESPACE_URL, "login:" + payload.email))
        if user:
            user = await access.locked_user(session, user.id)
    if user is None or not await asyncio.to_thread(verify_password, payload.password, user.password_hash):
        raise APIError("invalid_credentials", "Invalid email or password", 401)
    if not user.is_active:
        raise APIError("user_inactive", "User account is inactive", 403)
    sid = None
    if exchange:
        from ...paper_exchange import authenticator

        await authenticator.login(session, request, user, payload.factor)
        sid = await access.issue(session, user, request)
    token = create_access_token(user.id, session_id=sid)
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=token,
        expires_in=get_settings().jwt_expiry_minutes * 60,
        user_id=user.id,
    )


@router.post("/tokens", response_model=ApiTokenOut, status_code=201)
async def create_token(
    request: Request,
    response: Response,
    payload: ApiTokenCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ApiTokenOut:
    if hasattr(request.app.state, "exchange_instance"):
        from ...paper_exchange.access import confirm, interactive

        owner = await interactive(session, user, request)
        await confirm(request, owner, payload.current_password or "")
    response.headers["Cache-Control"] = "no-store"
    plaintext, token_hash = generate_api_token()
    token = await ApiTokenRepository(session).create(user.id, payload.name, token_hash)
    await session.commit()
    return ApiTokenOut(
        id=token.id,
        name=token.name,
        created_at=token.created_at,
        token=plaintext,
    )


@router.get("/tokens", response_model=list[ApiTokenOut])
async def list_tokens(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ApiTokenOut]:
    tokens = await ApiTokenRepository(session).list_for_user(user.id)
    return [
        ApiTokenOut(
            id=t.id,
            name=t.name,
            created_at=t.created_at,
            last_used_at=t.last_used_at,
            revoked_at=t.revoked_at,
        )
        for t in tokens
    ]


@router.delete("/tokens/{token_id}", status_code=204)
async def revoke_token(
    token_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    repo = ApiTokenRepository(session)
    tokens = await repo.list_for_user(user.id)
    match = next((t for t in tokens if t.id == token_id), None)
    if match is None:
        raise APIError("not_found", "API token not found", 404)
    await repo.revoke(match)
    await session.commit()
