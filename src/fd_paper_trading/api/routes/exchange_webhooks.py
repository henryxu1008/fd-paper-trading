"""Interactive management for the local simulator's signed event receiver."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ...paper_exchange import access, webhooks
from .exchange_security import DB, Owner, private
from .paper_exchange import Command

router = APIRouter(prefix="/exchange/developer/webhooks", tags=["practice webhooks"],
                   dependencies=[Depends(private)])


class Subscribe(Command):
    url: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=128, repr=False)


class Revoke(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=128, repr=False)


@router.get("")
async def show(request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    hook = await webhooks.current(db, owner.id)
    return {"enabled": webhooks.box(state) is not None, "endpoint": webhooks.endpoint(state),
            "webhook": webhooks.snapshot(hook, state) if hook else None}


@router.post("", status_code=201)
async def subscribe(request: Request, data: Subscribe, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, data.password)
    return await webhooks.create(db, request, owner, data)


@router.post("/{hook_id}/revoke")
async def unsubscribe(hook_id: UUID, data: Revoke, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, data.password)
    return await webhooks.revoke(db, request, owner, hook_id)
