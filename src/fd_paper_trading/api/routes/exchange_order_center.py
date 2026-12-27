"""Session-only, cross-environment order reads. No execution commands."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ...paper_exchange import order_center
from ...paper_exchange.account_context import ReadView
from .exchange_security import DB, Owner, private

router = APIRouter(prefix="/exchange/order-center", tags=["order center"], dependencies=[Depends(private)])
Origin = Literal["paper", "demo", "live", "imported"]
Reference = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


async def _reader(request: Request, db: DB, owner: Owner) -> ReadView:
    state = request.app.state
    return await ReadView.snapshot(db, owner.id, state.exchange_clock, state.exchange_tape)


Reader = Annotated[ReadView, Depends(_reader)]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: Literal["all", "open", "closed", "attention"] = "all"
    environment: Literal["paper", "demo", "live"] | None = None
    venue: Literal["okx", "binance"] | None = None
    account: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    symbol: str | None = Field(default=None, pattern=r"^[A-Z0-9_.-]{1,16}$")
    source: Literal["manual", "copy", "strategy", "trader", "bot", "plan", "rehearsal", "imported"] | None = None
    q: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,64}$")


class Filters(Selection):
    before: str | None = Field(default=None, pattern=r"^[0-9]{1,12}\.(paper|demo|live|imported)\.[A-Za-z0-9_-]{1,64}$")
    limit: int = Field(default=30, ge=1, le=50)


class QualityFilters(Selection):
    window_days: int | None = Field(default=None, ge=1, le=365)


@router.get("")
async def orders(exchange: Reader, filters: Annotated[Filters, Query()]) -> dict:
    return await order_center.page(exchange, filters)


@router.get("/quality")
async def quality(exchange: Reader, filters: Annotated[QualityFilters, Query()]) -> dict:
    return await order_center.quality(exchange, filters)


@router.get("/{origin}/{reference}")
async def detail(origin: Origin, reference: Reference, exchange: Reader) -> dict:
    return await order_center.detail(exchange, origin, reference)
