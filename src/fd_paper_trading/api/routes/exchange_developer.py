"""Separate local exchange key management from the narrow SDK-facing HTTP surface."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ...paper_exchange import access, developer
from ...paper_exchange.portfolio import observed_portfolio
from ...paper_exchange.review import orders
from ...paper_exchange.service import Exchange
from ..errors import APIError
from . import paper_exchange as trading
from .exchange_review import OrderFilters
from .exchange_security import DB, Owner, private

router = APIRouter(prefix="/exchange/developer", tags=["practice developer API"], dependencies=[Depends(private)])
_key = HTTPBearer(auto_error=False, scheme_name="PracticeKey", bearerFormat="fdp_…")


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=128, repr=False)


class Issue(Confirm):
    request_id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48,
                                         pattern=r"^[^\p{C}]+$")]
    scope: Literal["read", "trade"]
    days: Literal[7, 30, 90]


@router.get("/keys")
async def list_keys(db: DB, owner: Owner) -> dict:
    return await developer.listing(db, owner)


@router.post("/keys")
async def issue_key(payload: Issue, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, payload.password)
    return await developer.issue(db, request, owner, payload)


@router.post("/keys/{key_id}/revoke")
async def revoke_key(key_id: UUID, payload: Confirm, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, payload.password)
    return await developer.revoke(db, request, owner, key_id)


def _principal(*, write: bool):
    async def authorize(
        request: Request, db: DB, bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_key)],
    ) -> Exchange:
        if bearer is None or len(request.headers.getlist("authorization")) != 1:
            raise APIError("unauthorized", "Provide one practice developer key", 401)
        return await developer.authorize(db, request.app.state, bearer.credentials, write=write)
    return Depends(authorize)


Read = Annotated[Exchange, _principal(write=False)]
Trade = Annotated[Exchange, _principal(write=True)]


@router.get("/markets")
async def markets(
    request: Request, exchange: Read, symbol: trading._Symbol | None = None, timeframe: str = "1m",
    limit: int = Query(240, ge=1, le=300),
) -> dict:
    return await request.app.state.exchange_feed.market(exchange.clock(), symbol, timeframe, limit)


@router.get("/portfolio")
async def balances(exchange: Read) -> dict:
    return await observed_portfolio(exchange, positions_only=True)


@router.get("/orders")
async def list_orders(exchange: Read, filters: Annotated[OrderFilters, Query()]) -> dict:
    return await orders(exchange, filters.model_dump())


@router.get("/orders/{order_id}")
async def order_detail(exchange: Read, order_id: Annotated[str, Path(min_length=1, max_length=36)]) -> dict:
    # Use the same grouping as the order center for partial fills, TWAP, and copy executions.
    page = await orders(exchange, {**OrderFilters().model_dump(), "order_id": order_id})
    if not page["items"]:
        raise APIError("not_found", "Order not found", 404)
    return page["items"][0]


# Only these three commands are exposed. The shared command adapters retain
# strict schemas, validation, quote age, request identity and telemetry.
@router.post("/orders")
async def place_order(
    request: Request, exchange: Trade,
    payload: Annotated[trading.Spot | trading.Futures | trading.Options, Field(discriminator="product")],
) -> dict:
    receipt = await trading.place(request, payload, exchange)
    # The web receipt for a plain partial limit identifies its first fill.
    # Expose the cancellable order consistently without rewriting the ledger.
    parent_id = (receipt["execution"] or {}).get("parent_id")
    if parent_id and parent_id != receipt["id"]:
        return {**receipt, "id": parent_id, "fill_id": receipt["id"]}
    return receipt


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: UUID, payload: trading.Command, exchange: Trade) -> dict:
    return await trading.cancel(order_id, payload, exchange)


@router.post("/orders/{order_id}/close")
async def close_order(order_id: UUID, payload: trading.Close, exchange: Trade) -> dict:
    return await trading.close(order_id, payload, exchange)
