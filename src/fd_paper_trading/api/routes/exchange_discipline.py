"""Account-owner controls for personal practice limits."""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import Field, StrictInt, field_validator

from ...paper_exchange import access, discipline
from ...paper_exchange.service import Exchange
from .exchange_security import Owner, Verify, private
from .paper_exchange import _exchange

router = APIRouter(prefix="/exchange/discipline", tags=["practice limits"], dependencies=[Depends(private)])
Venue = Annotated[Exchange, Depends(_exchange)]


class Change(Verify):
    version: StrictInt = Field(ge=0, le=2**53 - 1)
    current_password: str = Field(min_length=1, max_length=128, repr=False)


class Limits(Change):
    max_orders: StrictInt | None = Field(ge=1, le=1000)
    max_loss: str | None = Field(max_length=13, pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,2})?$")

    @field_validator("max_loss")
    @classmethod
    def amount(cls, value):
        if value is not None and not 0 < Decimal(value) <= 1_000_000_000:
            raise ValueError("Use a positive USDT amount up to one billion")
        return value


class Cooldown(Change):
    minutes: StrictInt

    @field_validator("minutes")
    @classmethod
    def duration(cls, value):
        if value not in (15, 60, 240, 1440):
            raise ValueError("Choose 15, 60, 240 or 1440 minutes")
        return value


@router.get("")
async def overview(owner: Owner, exchange: Venue) -> dict:
    return await discipline.snapshot(exchange)


@router.put("")
async def replace_limits(data: Limits, request: Request, owner: Owner, exchange: Venue) -> dict:
    await access.confirm(request, owner, data.current_password)
    return await discipline.update(
        exchange, owner, request, data.version, max_orders=data.max_orders,
        max_loss=Decimal(data.max_loss) if data.max_loss is not None else None,
    )


@router.post("/cooldown")
async def start_break(data: Cooldown, request: Request, owner: Owner, exchange: Venue) -> dict:
    await access.confirm(request, owner, data.current_password)
    return await discipline.update(exchange, owner, request, data.version, minutes=data.minutes)
