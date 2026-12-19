"""Loopback-only paper venue. Public quotes, authenticated account operations."""

import asyncio
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from async_lru import alru_cache
from fastapi import APIRouter, Depends, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...paper_exchange import inbox, risk
from ...paper_exchange.assets import RATES
from ...paper_exchange.catalogue import (
    FUTURES_FEE, GRANT, LEVERAGES, QUANTITY_STEP, SPOT_FEE, TICKERS, TIMEFRAMES,
)
from ...paper_exchange.leaders import EXAMPLES, leaderboard
from ...paper_exchange.models import Following
from ...paper_exchange.portfolio import export_csv, history, observed_portfolio, performance
from ...paper_exchange.rules import FUNDING_INTERVAL, PREMIUM_RATES, liquidation_preview, number
from ...paper_exchange.service import Exchange, resolve_pair
from ...persistence.models import User
from ..errors import APIError
from .ws import stream_identity

router = APIRouter(prefix="/exchange", tags=["local paper exchange"])

_Amount = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?$")]
_Symbol = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z]{5,12}$")]
_Asset = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z]{2,8}$")]
_Section = Literal["all", "assets", "trading", "copy"]
_Money = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,8})?$")]


class AlertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: _Symbol
    direction: Literal["above", "below"]
    target: _Amount


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: StrictInt | None = Field(None, gt=0, le=2**63 - 1)
    through: StrictInt | None = Field(None, gt=0, le=2**63 - 1)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class Quoted(Command):
    quoted_at: StrictInt = Field(ge=0)


class CopyStart(Quoted):
    leader: str = Field(min_length=1, max_length=32)
    budget: _Amount
    fixed: _Amount | None = None
    stop_pct: _Amount | None = None
    take_pct: _Amount | None = None
    mirror: StrictBool = False


class CopyCommand(Command):
    operation: Literal["pause", "resume", "stop"]


class CashCommand(Command):
    operation: Literal["deposit", "withdraw", "transfer_in", "transfer_out"]
    amount: _Money


class Convert(Quoted):
    operation: Literal["convert"]
    from_asset: _Asset
    to_asset: _Asset
    amount: _Money


class Reset(Command):
    operation: Literal["reset"]
    expected_sequence: StrictInt = Field(ge=1)
    confirm: Literal["RESET"]


class Place(Quoted):
    symbol: _Symbol
    quantity: _Amount


class RiskFields(BaseModel):
    take_profit: _Amount | None = None
    stop_loss: _Amount | None = None
    trail_pct: _Amount | None = None


class ProtectiveOrder(Place, RiskFields):
    limit_price: _Amount | None = None
    stop_price: _Amount | None = None


class Spot(ProtectiveOrder):
    product: Literal["spot"]
    side: Literal["BUY", "SELL"]
    oco: StrictBool | None = None
    time_in_force: Literal["IOC", "FOK", "GTC"] | None = None
    post_only: StrictBool | None = None
    queue: StrictBool | None = None
    display_quantity: _Amount | None = None
    twap_slices: StrictInt | None = None
    twap_interval: StrictInt | None = None


class Futures(ProtectiveOrder):
    product: Literal["futures"]
    side: Literal["LONG", "SHORT"]
    leverage: StrictInt
    margin_mode: Literal["isolated", "cross"] | None = None
    position_mode: Literal["hedge", "one_way"] | None = None


class Options(Place):
    product: Literal["options"]
    side: Literal["CALL", "PUT"]
    duration: StrictInt
    offset_ticks: StrictInt = Field(default=0, ge=0, le=100)


class FollowChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class Close(Quoted):
    quantity: _Amount | None = None


class AddMargin(Quoted):
    amount: _Amount


class Protect(Quoted, RiskFields):
    pass


def _exchange(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Exchange:
    return Exchange(session, user.id, request.app.state.exchange_clock, request.app.state.exchange_tape)


def _limit_orders(request: Request, user: User = Depends(get_current_user)) -> None:
    if not request.app.state.exchange_limiter.allow(user.id):
        raise APIError("rate_limited", "Too many order requests", 429)


@router.get("/markets")
async def markets(
    request: Request, response: Response,
    symbol: _Symbol | None = None, timeframe: str = "1m", limit: int = Query(240, ge=1, le=300),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await _snapshot(request.app.state, symbol, timeframe, limit)


async def _snapshot(state, symbol, timeframe, limit=240):
    return await state.exchange_feed.market(state.exchange_clock(), symbol, timeframe, limit)


class ExchangeFeed:
    """One in-flight market read per subscription and one valuation per owner per second."""

    def __init__(self, state):
        self.state = state
        # Each venue owns both caches. Only immutable response data is shared.
        self.market = alru_cache(maxsize=128, ttl=1)(self._market)
        self.account = alru_cache(maxsize=256, ttl=1)(self._account)

    async def close(self):
        await self.market.cache_close()
        await self.account.cache_close()

    async def _market(self, now, symbol, timeframe, limit):
        return await _market_data(self.state, now, symbol, timeframe, limit)

    async def _account(self, owner, second):
        state = self.state
        async with state.db.session_factory() as session:
            exchange = Exchange(session, owner, lambda: second, state.exchange_tape)
            result = await observed_portfolio(exchange)
            user = await session.get(User, owner)
            result["user"] = {"is_admin": user.is_admin, "id": str(user.id),
                              "email": user.email, "created_at": user.created_at.isoformat()}
            return result


async def _market_data(state, now, symbol, timeframe, limit):
    if timeframe not in TIMEFRAMES:
        raise APIError("invalid_timeframe", "Unknown candle interval")
    pair = resolve_pair(symbol) if symbol else None
    tape = state.exchange_tape
    data = await tape.snapshot(now, pair, timeframe, limit)
    if pair and data["detail"]["book"]["bids"]:
        quote = tape.frame(pair.symbol, data["time"]).quote
        data["detail"]["liquidation"] = liquidation_preview(quote.bid, quote.ask)
    data["rules"] = {
        "tick": tape.tick, "grant": str(GRANT), "spot_fee": str(SPOT_FEE), "futures_fee": str(FUTURES_FEE),
        "funding_rate": number(risk.funding_rate((data.get("detail") or {}).get("book"))),
        "risk_tiers": risk.tiers(), "funding_interval": FUNDING_INTERVAL,
        "quantity_step": str(QUANTITY_STEP), "leverages": LEVERAGES, "tickers": TICKERS,
        "premiums": {str(k): str(v) for k, v in PREMIUM_RATES.items()},
        "rates": {symbol: number(rate) for symbol, rate in RATES.items()},
    }
    return data


@router.get("/replay")
async def replay(
    request: Request, response: Response, symbol: _Symbol,
    until: int | None = Query(None, ge=0), limit: int = Query(300, ge=1, le=300),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Read-only history of marks and the top of book. Never changes the venue clock."""
    response.headers["Cache-Control"] = "no-store"
    state = request.app.state
    pair = resolve_pair(symbol)
    tape = state.exchange_tape
    now = state.exchange_clock()
    end = min(now, until) if until is not None else now
    window = limit * tape.tick if tape.name == "local_synthetic" else 900
    frames = await tape.replay(session, pair.symbol, max(0, end - window), end)
    return {"symbol": symbol, "source": tape.name, "samples": [
        {"time": f.at, "price": number(f.mark), "bid": number(f.quote.bid), "ask": number(f.quote.ask)}
        for f in frames[-limit:]
    ]}


@router.get("/leaders")
async def demo_leaders(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await leaderboard(request.app.state.exchange_clock(), request.app.state.exchange_tape)


@router.websocket("/stream")
async def stream(socket: WebSocket, symbol: _Symbol | None = None, timeframe: str = "1m"):
    """A public market snapshot and, only for the authenticated owner, portfolio events."""
    await socket.accept()
    state = socket.app.state
    try:
        if timeframe not in TIMEFRAMES:
            await socket.close(code=4400)
            return
        if symbol:
            resolve_pair(symbol)
        hello = await asyncio.wait_for(socket.receive_json(), 5)
        if not isinstance(hello, dict) or hello.get("type") != "subscribe":
            await socket.close(code=4400)
            return
        token = hello.get("token")
        previous = None
        while True:
            started = asyncio.get_running_loop().time()
            message = {"market": await _snapshot(state, symbol, timeframe)}
            if token is not None:
                identity = await stream_identity(socket, token)
                if not identity:
                    await socket.close(code=4401)
                    return
                account = await state.exchange_feed.account(identity[0], state.exchange_clock())
                # Existing clients continue to get full frames. A delta always
                # refers to this socket's last full sequence, never another user.
                if hello.get("delta") is True and previous == account["sequence"]:
                    message["account_delta"] = {k: v for k, v in account.items() if k != "history"}
                else:
                    message["account"] = account
                previous = account["sequence"]
            await asyncio.wait_for(socket.send_json(message), 5)
            # A buffered send can succeed after a tab has gone away. Consume
            # disconnects before doing more market and wallet work for it.
            delay = max(0.1, 1 - (asyncio.get_running_loop().time() - started))
            try:
                async with asyncio.timeout(delay):
                    while True:
                        if (await socket.receive())["type"] == "websocket.disconnect":
                            return
            except TimeoutError:
                continue
    except (WebSocketDisconnect, TimeoutError):
        return
    except (ValueError, APIError):
        await socket.close(code=4400)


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
    data = await observed_portfolio(exchange)
    data["user"] = {"id": str(user.id), "email": user.email, "created_at": user.created_at.isoformat(),
                    "is_admin": user.is_admin}
    return data


@router.get("/messages")
async def messages(
    response: Response, category: Literal["all", "price", "risk", "trade", "option"] = "all",
    unread: bool = False, before: int | None = Query(None, gt=0, le=2**63 - 1),
    exchange: Exchange = Depends(_exchange),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    return await inbox.messages(exchange, category, unread, before)


@router.post("/messages/read")
async def read_messages(payload: ReadRequest, exchange: Exchange = Depends(_exchange)) -> dict:
    return await inbox.mark_read(exchange, payload.id, payload.through)


@router.get("/alerts")
async def price_alerts(response: Response, exchange: Exchange = Depends(_exchange)) -> list[dict]:
    response.headers["Cache-Control"] = "private, no-store"
    return await inbox.alerts(exchange)


@router.post("/alerts", dependencies=[Depends(_limit_orders)])
async def add_alert(payload: AlertRequest, exchange: Exchange = Depends(_exchange)) -> dict:
    return await inbox.create(exchange, resolve_pair(payload.symbol), payload.direction, Decimal(payload.target))


@router.delete("/alerts/{alert_id}", status_code=204)
async def remove_alert(alert_id: UUID, exchange: Exchange = Depends(_exchange)) -> None:
    await inbox.cancel(exchange, alert_id)


@router.get("/history")
async def ledger(
    response: Response, before: int | None = Query(None, ge=1, le=2**63 - 1),
    section: _Section = "all", leader: str | None = None, symbol: _Symbol | None = None,
    exchange: Exchange = Depends(_exchange),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    return await history(exchange, before, section, leader, symbol)


@router.get("/history.csv")
async def download_history(
    section: _Section = "all", leader: str | None = None, symbol: _Symbol | None = None,
    exchange: Exchange = Depends(_exchange),
) -> StreamingResponse:
    return StreamingResponse(export_csv(exchange, section, leader, symbol), media_type="text/csv", headers={
        "Cache-Control": "private, no-store", "Content-Disposition": 'attachment; filename="fd-paper-ledger.csv"',
    })


@router.get("/performance")
async def account_performance(response: Response, exchange: Exchange = Depends(_exchange)) -> list[dict]:
    response.headers["Cache-Control"] = "private, no-store"
    return await performance(exchange)


@router.post("/copies", dependencies=[Depends(_limit_orders)])
async def copy_start(payload: CopyStart, exchange: Exchange = Depends(_exchange)) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {"action": "copy_start", **fields})


@router.post("/copies/{plan_id}", dependencies=[Depends(_limit_orders)])
async def copy_control(plan_id: UUID, payload: CopyCommand, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "copy_control", "id": str(plan_id), "operation": payload.operation,
    })


@router.post("/assets", dependencies=[Depends(_limit_orders)])
async def change_assets(
    payload: Annotated[CashCommand | Convert | Reset, Field(discriminator="operation")],
    exchange: Exchange = Depends(_exchange),
) -> dict:
    fields = payload.model_dump(exclude={"request_id"})
    return await exchange.execute(payload.request_id, {"action": "asset", **fields})


@router.post("/orders", dependencies=[Depends(_limit_orders)])
async def place(
    payload: Annotated[Spot | Futures | Options, Field(discriminator="product")],
    exchange: Exchange = Depends(_exchange),
) -> dict:
    if isinstance(payload, Options) and payload.duration not in PREMIUM_RATES:
        raise APIError("invalid_duration", "Unsupported expiry")
    fields = payload.model_dump(mode="json", exclude={"request_id"}, exclude_none=True)
    if isinstance(payload, Spot):
        fields.setdefault("limit_price", None)  # V1 idempotency payload
    return await exchange.execute(payload.request_id, {"action": "place", **fields})


@router.post("/orders/{order_id}/cancel", dependencies=[Depends(_limit_orders)])
async def cancel(order_id: UUID, payload: Command, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {"action": "cancel", "id": str(order_id)})


@router.post("/orders/{order_id}/close", dependencies=[Depends(_limit_orders)])
async def close(order_id: UUID, payload: Close, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "close", "id": str(order_id), "quoted_at": payload.quoted_at,
        **({"quantity": payload.quantity} if payload.quantity is not None else {}),
    })


@router.post("/orders/{order_id}/margin", dependencies=[Depends(_limit_orders)])
async def margin(order_id: UUID, payload: AddMargin, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "margin", "id": str(order_id), "quoted_at": payload.quoted_at, "amount": payload.amount,
    })


@router.post("/orders/{order_id}/protect", dependencies=[Depends(_limit_orders)])
async def protect(order_id: UUID, payload: Protect, exchange: Exchange = Depends(_exchange)) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "protect", "id": str(order_id),
        **payload.model_dump(exclude={"request_id"}, exclude_none=True),
    })
