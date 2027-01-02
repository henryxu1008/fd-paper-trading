"""Customer trial account endpoints. Only mounted on a bound synthetic trial."""
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ...paper_exchange import access, trial, trial_progress
from ...persistence.models import User
from ..errors import APIError
from .trial_fields import Batch
from .exchange_security import DB, Owner, Recover, Verify, private, replace_password

router = APIRouter(tags=["customer trial"], dependencies=[Depends(private)])
INVITATIONS = "/exchange/admin/trial/invitations"


class Send(Verify):
    batch: Batch | None = None
    email: str = Field(min_length=1, max_length=320)


class ManualInvites(Verify):
    batch: Batch | None = None
    count: int = Field(default=1, strict=True, ge=1, le=50)
    emails: list[Annotated[str, Field(min_length=1, max_length=320)]] = Field(default_factory=list, max_length=50)
    valid_days: int = Field(default=1, strict=True, ge=1, le=30)
    initial_usdt: int = Field(default=10000, strict=True, ge=1, le=1_000_000)


class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1, max_length=320)


async def administrator(user: Owner) -> User:
    if not user.is_admin:
        raise APIError("forbidden", "Trial administration requires a full administrator", 403)
    return user


Administrator = Annotated[User, Depends(administrator)]


@router.get("/exchange/trial/progress")
async def progress(db: DB, user: Owner) -> dict:
    return await trial_progress.progress(db, user.id)


@router.get(INVITATIONS)
async def invitations(request: Request, db: DB, admin: Administrator, batch: Batch | None = None,
                      page: int = Query(1, ge=1, le=2147483647)) -> dict:
    return await trial.invitations(db, request.app.state.trial, batch, page)


@router.post(INVITATIONS, status_code=201)
async def issue_invitation(data: Send, request: Request, db: DB, admin: Administrator) -> dict:
    await access.confirm(request, admin, data.current_password)
    return await trial.invite(db, request.app.state.trial, data.email, admin=admin, batch=data.batch)


@router.post(INVITATIONS + "/manual", status_code=201)
async def generate_invitations(data: ManualInvites, request: Request, db: DB, admin: Administrator) -> dict:
    await access.confirm(request, admin, data.current_password)
    return await trial.manual(db, request.app.state.trial, admin=admin, count=data.count, emails=data.emails,
                              batch=data.batch or "default", valid_days=data.valid_days, initial_usdt=data.initial_usdt)


@router.post(INVITATIONS + "/{invitation_id}/revoke", status_code=204)
async def revoke_invitation(invitation_id: UUID, data: Verify, request: Request, db: DB, admin: Administrator) -> None:
    await access.confirm(request, admin, data.current_password)
    await trial.revoke(db, invitation_id, admin)


@router.post("/auth/trial/request-reset", status_code=202)
async def request_reset(data: ResetRequest, request: Request, tasks: BackgroundTasks) -> None:
    state = request.app.state
    try:
        email = trial.address(data.email)
    except APIError:
        return
    if state.trial_mail_limiter.allow(uuid5(NAMESPACE_URL, email)):
        tasks.add_task(trial.request_reset, state.db.session_factory, state.trial, email)


@router.post("/auth/trial/reset", status_code=204)
async def reset(data: Recover, request: Request, db: DB) -> None:
    email = trial.address(data.email)
    access.limit(request, uuid5(NAMESPACE_URL, "trial-reset:" + email))
    user = await trial.consume_reset(db, email, data.code)
    await replace_password(request, db, user, data.new_password, "password_recovered")
