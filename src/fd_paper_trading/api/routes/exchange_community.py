"""Private rewards and voluntary anonymous weekly leaderboards."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from ...paper_exchange import community, governance
from ...paper_exchange.service import Exchange
from .exchange_security import Owner, private, session_owner
from .paper_exchange import Command, _exchange, _limit_orders

router = APIRouter(prefix="/exchange/community", tags=["local activities"],
                   dependencies=[Depends(private), Depends(session_owner)])
Venue = Annotated[Exchange, Depends(_exchange)]


class Reward(Command):
    reward: Literal["referral", "first_fill", "three_days"]


class Join(Command):
    revision: int = Field(strict=True, gt=0, le=2**63 - 1)


@router.get("/portal")
async def portal(exchange: Venue, user: Owner) -> dict:
    return await governance.portal(exchange, user)


@router.get("/content")
async def content(exchange: Venue, kind: Literal["activity", "announcement"],
                  before: int | None = Query(None, ge=1, le=2**63 - 1)) -> dict:
    return await governance.listing(exchange.session, exchange.user_id, exchange.clock(), kind=kind, before=before)


@router.post("/activities/{activity_id}/join", dependencies=[Depends(_limit_orders)])
async def join(activity_id: Annotated[int, Path(gt=0, le=2**63 - 1)], data: Join, exchange: Venue) -> dict:
    return await governance.join(exchange, activity_id, data)


class Enrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    week: int = Field(strict=True, ge=0, le=2**63 - 1)


@router.get("")
async def membership(exchange: Venue) -> dict:
    return await community.overview(exchange)


@router.post("/claim", dependencies=[Depends(_limit_orders)])
async def claim(data: Reward, exchange: Venue) -> dict:
    return await exchange.execute(data.request_id, {"action": "reward", "reward": data.reward})


@router.get("/contest")
async def standings(exchange: Venue, previous: bool = False) -> dict:
    return await community.standings(exchange, previous)


@router.post("/contest", status_code=204, dependencies=[Depends(_limit_orders)])
async def enroll(data: Enrollment, exchange: Venue) -> None:
    await community.enroll(exchange, data.week)
