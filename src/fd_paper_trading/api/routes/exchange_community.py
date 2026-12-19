"""Private rewards and voluntary anonymous weekly leaderboards."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from ...paper_exchange import community
from ...paper_exchange.service import Exchange
from .exchange_security import private, session_owner
from .paper_exchange import Command, _exchange, _limit_orders

router = APIRouter(prefix="/exchange/community", tags=["local activities"],
                   dependencies=[Depends(private), Depends(session_owner)])
Venue = Annotated[Exchange, Depends(_exchange)]


class Reward(Command):
    reward: Literal["referral", "first_fill", "three_days"]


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
