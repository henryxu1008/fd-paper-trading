"""Private paper exchange order history and performance review."""

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...paper_exchange.catalogue import PAIRS
from ...paper_exchange.review import orders, orders_csv, review, review_csv
from ...paper_exchange.service import Exchange, resolve_pair
from ...paper_exchange.stress import stress
from .exchange_workspace import export_slot
from .paper_exchange import _OrderId, _Symbol, _exchange

router = APIRouter(prefix="/exchange", tags=["local paper exchange"])
_PRIVATE = "private, no-store"
_Shock = Annotated[str, Field(strict=True, pattern=r"^[+-]?(?:0|[1-9][0-9]?)(?:\.[0-9]{1,2})?$")]


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shock_pct: _Shock
    overrides: dict[_Symbol, _Shock] = Field(default_factory=dict, max_length=len(PAIRS))


@router.post("/stress")
async def stress_report(
    payload: Scenario, response: Response, exchange: Exchange = Depends(_exchange),
) -> dict:
    """Revalue current inventory. Per-symbol shocks replace the common percentage."""
    response.headers["Cache-Control"] = _PRIVATE
    overrides = {resolve_pair(symbol).symbol: Decimal(pct) for symbol, pct in payload.overrides.items()}
    return await stress(exchange, Decimal(payload.shock_pct), overrides)


class ReviewFilters(BaseModel):
    """UTC Unix seconds. The start is inclusive, the end exclusive."""

    model_config = ConfigDict(extra="forbid")
    symbol: _Symbol | None = None
    product: Literal["spot", "futures", "options"] | None = None
    source: Literal["manual", "copy", "strategy", "trader", "bot"] | None = None
    start: int | None = Field(None, ge=0, le=2**63 - 1)
    end: int | None = Field(None, gt=0, le=2**63 - 1)

    @model_validator(mode="after")
    def check_filters(self):
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("The end must follow the start")
        if self.symbol:
            resolve_pair(self.symbol)
        return self


class OrderFilters(ReviewFilters):
    order_id: _OrderId | None = None
    status: Literal[
        "PENDING", "PARTIAL", "FILLED", "CANCELLED", "ACTIVE", "CLOSED", "LIQUIDATED", "EXPIRED"
    ] | None = None
    before: int | None = Field(None, gt=0, le=2**63 - 1)


def _download(name):
    return {"Cache-Control": _PRIVATE, "Content-Disposition": f'attachment; filename="fd-paper-{name}.csv"'}


@router.get("/orders")
async def order_history(
    response: Response, filters: Annotated[OrderFilters, Query()], exchange: Exchange = Depends(_exchange),
) -> dict:
    """Newest orders by creation, with their complete execution timeline."""
    response.headers["Cache-Control"] = _PRIVATE
    return await orders(exchange, filters.model_dump())


@router.get("/orders.csv", dependencies=[Depends(export_slot)])
async def export_orders(
    filters: Annotated[OrderFilters, Query()], exchange: Exchange = Depends(_exchange),
) -> StreamingResponse:
    return StreamingResponse(orders_csv(exchange, filters.model_dump()), media_type="text/csv",
                             headers=_download("orders"))


@router.get("/review")
async def trading_review(
    response: Response, filters: Annotated[ReviewFilters, Query()], exchange: Exchange = Depends(_exchange),
) -> dict:
    """UTC daily net results by fill time, limited to the current practice run."""
    response.headers["Cache-Control"] = _PRIVATE
    return await review(exchange, **filters.model_dump())


@router.get("/review.csv", dependencies=[Depends(export_slot)])
async def export_review(
    filters: Annotated[ReviewFilters, Query()], exchange: Exchange = Depends(_exchange),
) -> Response:
    report = await review(exchange, **filters.model_dump())
    return Response(review_csv(report), media_type="text/csv", headers=_download("review"))
