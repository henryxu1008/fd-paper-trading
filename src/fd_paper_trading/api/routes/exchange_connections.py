"""Explicit, session-only commands for exchange-hosted simulations."""
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...paper_exchange import access, connections, demo_rehearsal
from ...paper_exchange.execution import Venue, orders_for
from ...paper_exchange.service import Exchange
from ...paper_exchange.venue_adapter import Symbol
from .exchange_security import DB, Owner, Verify, private
from .paper_exchange import _exchange, _limit_orders

router = APIRouter(prefix="/exchange/connections", tags=["exchange simulations"], dependencies=[Depends(private)])
Account = Annotated[Exchange, Depends(_exchange)]
Amount = Annotated[str, Field(strict=True, max_length=19, pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?$")]


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Confirm(Verify):
    current_password: str = Field(min_length=1, max_length=128, repr=False)


class Preview(Empty):
    symbol: Symbol | None = None


class Rehearsal(Confirm):
    confirmation: Literal["OKX DEMO"]


class LimitOrder(Confirm):
    review_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_id: UUID
    symbol: Symbol
    side: Literal["BUY", "SELL"]
    quantity: Amount
    price: Amount

    @field_validator("quantity", "price")
    @classmethod
    def positive(cls, amount):
        if Decimal(amount) <= 0:
            raise ValueError("Expected a positive decimal")
        return amount


@router.get("")
async def overview(request: Request, db: DB, owner: Owner) -> dict:
    return await connections.overview(db, owner.id, request.app.state)


@router.post("/okx/rehearsals/preview", dependencies=[Depends(_limit_orders)])
async def preview(payload: Preview, request: Request, db: DB, owner: Owner) -> dict:
    return await demo_rehearsal.preview(db, request.app.state, owner.id, request.state.exchange_session_id, payload.symbol)


@router.post("/okx/rehearsals/{request_id}/run", dependencies=[Depends(_limit_orders)])
async def rehearse(request_id: UUID, payload: Rehearsal, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, payload.current_password)
    return await demo_rehearsal.execute(db, owner.id, request.state.exchange_session_id, request_id, resume=False)


@router.post("/okx/rehearsals/{request_id}/resume", dependencies=[Depends(_limit_orders)])
async def resume(request_id: UUID, payload: Confirm, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, payload.current_password)
    return await demo_rehearsal.execute(db, owner.id, request.state.exchange_session_id, request_id, resume=True)


@router.post("/{venue}/check", dependencies=[Depends(_limit_orders)])
async def check(venue: Venue, payload: Empty, db: DB, owner: Owner) -> dict:
    return await connections.check(db, owner.id, venue)


@router.post("/{venue}/orders", dependencies=[Depends(_limit_orders)])
async def submit(venue: Venue, payload: LimitOrder, request: Request, owner: Owner, exchange: Account) -> dict:
    await access.confirm(request, owner, payload.current_password)
    key = connections.check_review(request.app.state, owner.id, venue, payload.review_id)
    fields = payload.model_dump(include={"symbol", "side", "price", "quantity"})
    return await orders_for(exchange, venue, reviewed_key=key).place(payload.request_id, fields)


@router.post("/{venue}/orders/{request_id}/refresh", dependencies=[Depends(_limit_orders)])
async def refresh(venue: Venue, request_id: UUID, payload: Empty, owner: Owner, exchange: Account) -> dict:
    return await orders_for(exchange, venue).lookup(str(request_id))


@router.post("/{venue}/orders/{request_id}/cancel", dependencies=[Depends(_limit_orders)])
async def cancel(
    venue: Venue, request_id: UUID, payload: Confirm, request: Request, owner: Owner, exchange: Account,
) -> dict:
    await access.confirm(request, owner, payload.current_password)
    return await orders_for(exchange, venue).cancel(request_id)
