"""Authenticated history and research endpoints for the loopback venue only."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ...paper_exchange import laboratory
from ...paper_exchange.archive import period
from ...paper_exchange.data_quality import MAX_MINUTES
from .exchange_security import private
from .exchange_strategies import Venue, _Finite, _Series
from .paper_exchange import Command, _Amount, _Symbol

router = APIRouter(prefix="/exchange", tags=["local research"], dependencies=[Depends(private)])


class Companion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str = Field(min_length=1, max_length=32)
    grid: dict[str, _Series] = Field(min_length=1, max_length=5)
    weight_pct: StrictInt = Field(ge=1, le=99)


class Research(Command):
    symbols: list[_Symbol] = Field(min_length=1, max_length=4)
    timeframe: Literal["15m", "1h", "4h", "1d"]
    start: date
    end: date
    template: str = Field(min_length=1, max_length=32)
    grid: dict[str, _Series] = Field(min_length=1, max_length=5)
    budget: _Amount
    fee_bps: _Finite
    slippage_bps: _Finite
    delay_bars: StrictInt
    participation_pct: _Finite
    train_bars: StrictInt
    test_bars: StrictInt
    objective: Literal["return_pct", "sharpe", "drawdown_pct"]
    companions: list[Companion] | None = Field(None, min_length=1, max_length=3)
    replay_of: UUID | None = None


async def _lab(request: Request, exchange: Venue) -> laboratory.Laboratory:
    # Release the auth read transaction before downloading or doing any CPU work.
    await exchange.session.rollback()
    return request.app.state.exchange_lab


Lab = Annotated[laboratory.Laboratory, Depends(_lab)]


@router.get("/archive")
async def candles(exchange: Venue, lab: Lab, symbol: _Symbol, timeframe: str, start: date, end: date,
                  cached_only: bool = False) -> dict:
    bounds = period(start, end, exchange.clock())
    return await lab.reads.submit(exchange.user_id, lab.export, symbol, timeframe, *bounds, cached_only)


@router.get("/recording-quality")
async def recording_quality(exchange: Venue, lab: Lab, symbol: _Symbol,
                            minutes: Annotated[int, Query(ge=1, le=MAX_MINUTES)] = MAX_MINUTES,
                            until: int | None = None) -> dict:
    return await lab.recording(exchange.user_id, symbol, minutes, exchange.clock(), until)


@router.post("/research")
async def research(payload: Research, exchange: Venue, lab: Lab) -> dict:
    # Preserve request equality with reports created before optional fields existed.
    settings = payload.model_dump(mode="json", exclude={"request_id"}, exclude_none=True)
    return await lab.runs.submit(exchange.user_id, lab.run, exchange.user_id,
                                 payload.request_id, exchange.clock(), settings)


@router.get("/research")
async def reports(exchange: Venue, before: Annotated[int | None, Query(ge=1)] = None) -> dict:
    return await laboratory.summaries(exchange, before)


@router.get("/research/{report_id}")
async def report(exchange: Venue, report_id: UUID) -> dict:
    return await laboratory.get_report(exchange, report_id)


@router.get("/research/{report_id}/deviation")
async def deviation(exchange: Venue, lab: Lab, report_id: UUID) -> dict:
    return await laboratory.deviation(exchange, report_id, lab)
