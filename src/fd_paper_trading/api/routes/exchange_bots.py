"""Private funded spot automations. Reuse /copies/{id} for lifecycle commands."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ...paper_exchange import bots, copying
from ...paper_exchange.service import Exchange
from ..errors import APIError
from .exchange_security import private
from .paper_exchange import Quoted, _Amount, _Symbol, _exchange, _limit_orders

router = APIRouter(prefix="/exchange", tags=["local spot bots"], dependencies=[Depends(private)])


class Bot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: _Symbol
    budget: _Amount
    fixed: _Amount
    stop_pct: _Amount | None = None
    take_pct: _Amount | None = None


class Grid(Bot):
    bot: Literal["grid"]
    lower: _Amount
    upper: _Amount
    count: StrictInt = Field(ge=2, le=20)


class Recurring(Bot):
    bot: Literal["dca"]
    interval_bars: StrictInt = Field(ge=1, le=42)


class StartGrid(Grid, Quoted):
    pass


class StartRecurring(Recurring, Quoted):
    pass


@router.post("/bots/preview")
async def preview(
    payload: Annotated[Grid | Recurring, Field(discriminator="bot")],
    exchange: Annotated[Exchange, Depends(_exchange)],
    request: Request,
) -> dict:
    # Pricing a grid is a synchronous quote read. Do not take a backtest
    # slot or use the budget needed to place or cancel funded orders.
    if not request.app.state.bot_preview_limiter.allow(exchange.user_id):
        raise APIError("rate_limited", "Too many bot previews", 429)
    await exchange.session.rollback()
    now = exchange.clock()
    fields = payload.model_dump(exclude_none=True)
    copying.funding(fields)
    settings = bots.setup(fields, exchange, now)
    return bots.summary(settings, now)


@router.post("/bots", dependencies=[Depends(_limit_orders)])
async def start(
    payload: Annotated[StartGrid | StartRecurring, Field(discriminator="bot")],
    exchange: Annotated[Exchange, Depends(_exchange)],
) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {"action": "bot_start", "mirror": False, **fields})
