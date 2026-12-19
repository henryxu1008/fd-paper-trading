"""Authenticated paper template runs and opt-in public trading signals."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from ...paper_exchange import strategies
from ...paper_exchange.leaders import STEP
from ...paper_exchange.service import Exchange
from .exchange_security import Owner, private
from .paper_exchange import Command, Quoted, _Amount, _Symbol, _exchange, _limit_orders

router = APIRouter(prefix="/exchange", tags=["local template strategies"], dependencies=[Depends(private)])
Venue = Annotated[Exchange, Depends(_exchange)]
_Finite = Annotated[float, Field(strict=True, allow_inf_nan=False)]
_Writes = [Depends(_limit_orders)]


class Strategy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: _Symbol
    template: str = Field(min_length=1, max_length=32)
    params: dict[str, StrictInt | _Finite] = Field(min_length=1, max_length=5)
    budget: _Amount


class Funding(Quoted):
    budget: _Amount
    stop_pct: _Amount | None = None
    take_pct: _Amount | None = None
    mirror: StrictBool = False


class Start(Strategy, Funding):
    pass


class Subscribe(Funding):
    fixed: _Amount


class Publish(Command):
    alias: str = Field(pattern=r"^[a-zA-Z0-9_]{3,20}$")


@router.get("/strategies")
async def templates(exchange: Venue) -> dict:
    return strategies.catalog()


@router.post("/strategies/backtest", dependencies=_Writes)
async def backtest(payload: Strategy, exchange: Venue) -> dict:
    now = exchange.clock()
    return await strategies.backtest(exchange.tape, payload.model_dump(), now - now % STEP)


@router.post("/strategies", dependencies=_Writes)
async def start(payload: Start, exchange: Venue) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {"action": "strategy_start", **fields})


@router.post("/strategies/{plan_id}/publish", dependencies=_Writes)
async def publish(plan_id: UUID, payload: Publish, owner: Owner, exchange: Venue) -> dict:
    # Owner checks the interactive session and locks before the wallet, in the
    # same order as an operator disabling this account and removing its listings.
    return await exchange.execute(payload.request_id, {
        "action": "copy_control", "operation": "publish", "id": str(plan_id), "alias": payload.alias,
    })


@router.post("/strategies/{plan_id}/unpublish", dependencies=_Writes)
async def unpublish(plan_id: UUID, payload: Command, owner: Owner, exchange: Venue) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "copy_control", "operation": "unpublish", "id": str(plan_id),
    })


@router.get("/traders")
async def traders(exchange: Venue) -> dict:
    return await strategies.traders(exchange.session, exchange.user_id)


@router.post("/traders/{publication_id}/copy", dependencies=_Writes)
async def follow(publication_id: UUID, payload: Subscribe, exchange: Venue) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {
        "action": "trader_copy", "id": publication_id.hex, **fields,
    })
