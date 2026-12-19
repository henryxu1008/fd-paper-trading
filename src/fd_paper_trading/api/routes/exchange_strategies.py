"""Authenticated paper template runs and opt-in public trading signals."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from ...paper_exchange import strategies
from ...paper_exchange.leaders import STEP
from ...paper_exchange.service import Exchange
from ...paper_exchange.workshop import Workshop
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


_Series = Annotated[list[StrictInt | _Finite], Field(min_length=1, max_length=strategies.SCAN_LIMIT)]


class Scan(Strategy):
    grid: dict[str, _Series] = Field(min_length=1, max_length=4)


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
    share_performance: StrictBool = False


@router.get("/strategies")
async def templates(exchange: Venue) -> dict:
    return strategies.catalog()


async def _workshop(request: Request, exchange: Venue) -> Workshop:
    # Authentication already captured the owner. Return the read connection
    # to the pool before fetching the snapshot and running CPU-bound replays.
    await exchange.session.rollback()
    return request.app.state.exchange_workshop


Lab = Annotated[Workshop, Depends(_workshop)]


@router.post("/strategies/backtest")
async def backtest(payload: Strategy, exchange: Venue, workshop: Lab) -> dict:
    now = exchange.clock()
    return await workshop.preview(exchange.user_id, exchange.tape, payload.model_dump(), now - now % STEP)


@router.post("/strategies/scan")
async def scan(payload: Scan, exchange: Venue, workshop: Lab) -> dict:
    now = exchange.clock()
    return await workshop.run(exchange.user_id, exchange.tape, payload.model_dump(), now - now % STEP)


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
        **({"share_performance": True} if payload.share_performance else {}),
    })


@router.post("/strategies/{plan_id}/unpublish", dependencies=_Writes)
async def unpublish(plan_id: UUID, payload: Command, owner: Owner, exchange: Venue) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "copy_control", "operation": "unpublish", "id": str(plan_id),
    })


@router.get("/traders")
async def traders(exchange: Venue, days: Literal["7", "30", "90"] | None = None) -> dict:
    return await strategies.traders(exchange.session, exchange.user_id, exchange.clock(), int(days) if days else None)


@router.post("/traders/{publication_id}/copy", dependencies=_Writes)
async def follow(publication_id: UUID, payload: Subscribe, exchange: Venue) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {
        "action": "trader_copy", "id": publication_id.hex, **fields,
    })
