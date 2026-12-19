"""Loopback-only paper venue. Public quotes, authenticated account operations."""

import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...paper_exchange.catalogue import (
    FUTURES_FEE, GRANT, LEVERAGES, QUANTITY_STEP, SPOT_FEE, TICK, TICKERS, TIMEFRAMES,
)
from ...paper_exchange.leaders import EXAMPLES, leaderboard
from ...paper_exchange.market import quote_at, snapshot
from ...paper_exchange.models import Following
from ...paper_exchange.portfolio import history, portfolio
from ...paper_exchange.rules import PREMIUM_RATES, liquidation_preview
from ...paper_exchange.service import Exchange, resolve_pair
from ...persistence.models import User
from ..errors import APIError

router = APIRouter(prefix="/exchange", tags=["local paper exchange"])

_Amount = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?$")]
_Symbol = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z]{5,12}$")]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class Quoted(Command):
    quoted_at: StrictInt = Field(ge=0)


class Place(Quoted):
    symbol: _Symbol
    quantity: _Amount


class Spot(Place):
    product: Literal["spot"]
    side: Literal["BUY", "SELL"]
    limit_price: _Amount | None = None


class Futures(Place):
    product: Literal["futures"]
    side: Literal["LONG", "SHORT"]
    leverage: StrictInt


class Options(Place):
    product: Literal["options"]
    side: Literal["CALL", "PUT"]
    duration: StrictInt
    offset_ticks: StrictInt = Field(default=0, ge=0, le=100)


class FollowChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


def _exchange(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Exchange:
    return Exchange(session, user.id, request.app.state.exchange_clock)


def _limit_orders(request: Request, user: User = Depends(get_current_user)) -> None:
    if not request.app.state.exchange_limiter.allow(user.id):
        raise APIError("rate_limited", "Too many order requests", 429)


@router.get("/markets")
async def markets(
    request: Request, response: Response,
    symbol: _Symbol | None = None, timeframe: str = "1m", limit: int = Query(240, ge=1, le=300),
) -> dict:
    if timeframe not in TIMEFRAMES:
        raise APIError("invalid_timeframe", "Unknown candle interval")
    response.headers["Cache-Control"] = "no-store"
    pair = resolve_pair(symbol) if symbol else None
    data = await asyncio.to_thread(snapshot, request.app.state.exchange_clock(), pair, timeframe, limit)
    if pair:
        quote = quote_at(pair, data["time"])
        data["detail"]["liquidation"] = liquidation_preview(quote.bid, quote.ask)
    data["rules"] = {
        "tick": TICK, "grant": str(GRANT), "spot_fee": str(SPOT_FEE), "futures_fee": str(FUTURES_FEE),
        "quantity_step": str(QUANTITY_STEP), "leverages": LEVERAGES, "tickers": TICKERS,
        "premiums": {str(k): str(v) for k, v in PREMIUM_RATES.items()},
    }
    return data


@router.get("/leaders")
async def demo_leaders(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await asyncio.to_thread(leaderboard, request.app.state.exchange_clock())


@router.get("/following")
async def following(
    response: Response, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session),
) -> list[str]:
    response.headers["Cache-Control"] = "private, no-store"
    return list(await session.scalars(
        select(Following.leader).where(Following.user_id == user.id).order_by(Following.leader)
    ))


@router.put("/following/{leader}")
async def change_follow(
    leader: str, choice: FollowChoice, user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if leader not in EXAMPLES:
        raise APIError("not_found", "No such demo trader", 404)
    if choice.enabled:
        await session.execute(insert(Following).values(user_id=user.id, leader=leader).on_conflict_do_nothing())
    else:
        await session.execute(delete(Following).where(Following.user_id == user.id, Following.leader == leader))
    await session.commit()
    return {"id": leader, "enabled": choice.enabled}


@router.get("/portfolio")
async def wallet(
    response: Response, exchange: Exchange = Depends(_exchange), user: User = Depends(get_current_user),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    data = await portfolio(exchange)
    data["user"] = {"id": str(user.id), "email": user.email, "created_at": user.created_at.isoformat()}
    return data


@router.get("/history")
async def ledger(
    response: Response, before: int = Query(ge=1, le=2**63 - 1), exchange: Exchange = Depends(_exchange),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    return await history(exchange, before)


@router.post("/orders", dependencies=[Depends(_limit_orders)])
async def place(
    payload: Annotated[Spot | Futures | Options, Field(discriminator="product")],
    exchange: Exchange = Depends(_exchange),
) -> dict:
    if isinstance(payload, Options) and payload.duration not in PREMIUM_RATES:
        raise APIError("invalid_duration", "Unsupported expiry")
    fields = payload.model_dump(mode="json", exclude={"request_id"})
    return await exchange.execute(payload.request_id, {"action": "place", **fields})


@router.post("/orders/{order_id}/cancel", dependencies=[Depends(_limit_orders)])
async def cancel(order_id: UUID, payload: Command, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {"action": "cancel", "id": str(order_id)})


@router.post("/orders/{order_id}/close", dependencies=[Depends(_limit_orders)])
async def close(order_id: UUID, payload: Quoted, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "close", "id": str(order_id), "quoted_at": payload.quoted_at,
    })
