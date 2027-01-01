"""Loopback-only paper venue. Public quotes, authenticated account operations."""

import asyncio
import re
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import orjson
from fastapi import APIRouter, Depends, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, field_validator, model_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import RequestIdentity, get_current_user, get_session, invalid_credentials, jwt_identity, resolve_user
from ...paper_exchange import access, command_receipts, inbox, preferences, timed_options
from ...paper_exchange.catalogue import PAIRS, TIMEFRAMES
from ...paper_exchange.execution import orders_for
from ...paper_exchange.leaders import EXAMPLES, leaderboard
from ...paper_exchange.models import Entry, Following, MobileQuickPreference
from ...paper_exchange.portfolio import export_csv, history, observed_portfolio, performance
from ...paper_exchange.replication import shared_stream
from ...paper_exchange.rules import PREMIUM_RATES, number
from ...paper_exchange.service import Exchange, resolve_pair
from ...paper_exchange.tape import TRIAL_QUOTES, source_for
from ...persistence.models import User
from ..errors import APIError
from .exchange_admission import require_primary, trading_session
from .exchange_workspace import export_slot
from .exchange_security import DB, Owner, private
from .ws import stream_identity

router = APIRouter(prefix="/exchange", tags=["local paper exchange"])
trading = APIRouter(prefix="/exchange", tags=["local paper exchange"])

_SpotBudget = Annotated[str, StringConstraints(strict=True, pattern=r"^[1-9][0-9]{0,8}(?:\.[0-9]{1,2})?$")]
_Amount = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?$")]
_OrderId = Annotated[str, Field(pattern=r"^(?:copy-[1-9][0-9]{0,18}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$")]
_Symbol = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z]{5,12}$")]
_Asset = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z]{2,8}$")]
_Section = Literal["all", "assets", "trading", "copy"]
_Money = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,8})?$")]


class AlertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: _Symbol
    direction: Literal["above", "below"]
    target: _Amount


class QuickRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: UUID
    revision: StrictInt = Field(ge=0, lt=2**53 - 1)
    symbols: list[_Symbol] = Field(min_length=1, max_length=6)
    amounts: list[_SpotBudget] = Field(min_length=1, max_length=4)

    @field_validator("symbols")
    @classmethod
    def instruments(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values) or not all(symbol in PAIRS for symbol in values):
            raise ValueError("Use distinct practice instruments")
        return values

    @field_validator("amounts")
    @classmethod
    def budgets(cls, values: list[str]) -> list[str]:
        # Inclusive of fees. Keep the same precision on every client and
        # reject duplicates such as "50" and "50.00" before saving.
        budgets = [Decimal(value) for value in values]
        if len(set(budgets)) != len(budgets) or min(budgets) < 2:
            raise ValueError("Use distinct budgets of at least 2 USDT")
        return [format(budget.normalize(), "f") for budget in budgets]


class NotificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: UUID
    revision: StrictInt = Field(ge=0, lt=2**53 - 1)
    categories: list[Literal["trade", "price", "risk", "option"]] = Field(max_length=4)
    quiet_start: StrictInt | None = Field(ge=0, lt=1440)
    quiet_end: StrictInt | None = Field(ge=0, lt=1440)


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


class Options(Quoted):
    product: Literal["options"]
    symbol: _Symbol
    side: Literal["CALL", "PUT"]
    duration: StrictInt
    quantity: _Amount | None = None
    offset_ticks: StrictInt | None = Field(default=None, ge=0, le=100)
    max_premium: _Money | None = None
    stake_usdt: _SpotBudget | None = None
    return_bps: StrictInt | None = Field(default=None, ge=1, le=timed_options.MAX_RETURN_BPS)

    @model_validator(mode="after")
    def order_terms(self):
        if self.stake_usdt is None:
            if self.quantity is None or self.return_bps is not None:
                raise ValueError("Specify either quantity or USDT amount and reviewed return")
        elif self.return_bps is None or any(value is not None for value in (self.quantity, self.offset_ticks, self.max_premium)):
            raise ValueError("A timed option requires only a USDT amount and its reviewed return")
        return self


class FollowChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class Close(Quoted):
    quantity: _Amount | None = None


class ReplaceLimit(Quoted):
    expected_quantity: _Money
    expected_limit_price: Annotated[str, Field(strict=True, pattern=r"^(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,12})?$")]
    quantity: _Amount
    limit_price: _Amount


class AddMargin(Quoted):
    amount: _Amount


class Protect(Quoted, RiskFields):
    pass


async def _exchange(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Exchange:
    return Exchange(session, user.id, request.app.state.exchange_clock, request.app.state.exchange_tape)


async def _limit_orders(request: Request, user: User = Depends(get_current_user)) -> None:
    access.check_order_quota(request.app.state, user.id)


@router.get("/markets")
async def markets(
    request: Request, response: Response,
    symbol: _Symbol | None = None, timeframe: str = "1m", limit: int = Query(240, ge=1, le=300),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await _snapshot(request.app.state, symbol, timeframe, limit)


async def _snapshot(state, symbol, timeframe, limit=240):
    return await state.exchange_feed.market(state.exchange_clock(), symbol, timeframe, limit)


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
    provenance = {"book_kind": tape.book_kind(symbol)} if tape.name == TRIAL_QUOTES else {}
    return {"symbol": symbol, "source": source_for(tape, symbol), **provenance, "samples": [
        {"time": f.at, "price": number(f.mark), "bid": number(f.quote.bid), "ask": number(f.quote.ask),
         "depth_event_at": f.quote.ts_event or None, "depth_received_at": f.depth_received_at, "depth_clock": f.depth_clock}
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
        if token is None:
            await _frames(socket, symbol, timeframe, hello)
            return
        identity = await stream_identity(socket, token)
        if not identity:
            await socket.close(code=4401)
            return
        with state.workspace_limits.streams.claim(identity[0]):
            async with shared_stream(state, identity[0]):
                await _frames(socket, symbol, timeframe, hello, identity[0])
    except (WebSocketDisconnect, TimeoutError):
        return
    except APIError as exc:
        # A read replica can receive a first login before the primary's
        # portfolio request commits enrollment. Let the client back off.
        code = 4429 if exc.status_code == 429 else 4400
        await socket.close(code=1013 if exc.code == "wallet_unavailable" else code)
    except ValueError:
        await socket.close(code=4400)


async def _frames(socket, symbol, timeframe, hello, owner=None):
    state = socket.app.state
    previous = None
    interval = 1 if owner else next(state.workspace_limits.public_intervals)
    compressed = owner is None and hello.get("encoding") == "gzip"
    initial = True
    while True:
        started = asyncio.get_running_loop().time()
        # Give queued writes one short head start before a periodic public
        # refresh on the same loop. Preserve each socket's own deadline
        # (including this delay), initial snapshot and every private frame.
        if not initial and owner is None and state.workspace_limits.queued_placements:
            await asyncio.sleep(.2)
        initial = False
        if state.exchange_runtime.scheduler and not state.exchange_runtime.leader:
            await socket.close(code=1013)
            return
        market = await state.exchange_feed.market_snapshot(state.exchange_clock(), symbol, timeframe, 240)
        if owner is None:
            message = market.public_gzip if compressed else market.public_text
        else:
            account = await state.exchange_feed.account(owner, state.exchange_clock(), stream=True)
            # Recheck the original signed grant after any wait for the wallet,
            # including on the first frame. Never reuse another tab's grant.
            sid = socket.state.exchange_session_id
            if (not await state.exchange_feed.granted(owner, sid)
                    or jwt_identity(hello["token"], state.exchange_instance) != (owner, sid)):
                await socket.close(code=4401)
                return
            # Existing clients continue to get full frames. A delta always
            # refers to this socket's last full sequence, never another user.
            message = market.private_text(
                account, delta=hello.get("delta") is True and previous == account["sequence"],
                packed_market=hello.get("encoding") == "market-gzip",
            )
            previous = account["sequence"]
        if state.exchange_runtime.scheduler and not state.exchange_runtime.leader:
            await socket.close(code=1013)
            return
        async with asyncio.timeout(5):
            try:
                if compressed:
                    await socket.send_bytes(message)
                else:
                    await socket.send_text(message)
            except RuntimeError as exc:
                # Uvicorn SansIO can write after uvloop queued a disconnect.
                # Only translate that transport failure, never ASGI state errors.
                if not re.fullmatch(r"unable to perform operation on <TCPTransport closed=True "
                                    r"reading=False 0x[0-9a-fA-F]+>; the handler is closed", str(exc)):
                    raise
                raise WebSocketDisconnect(code=1006) from exc
        if owner and getattr(state, "exchange_replica", False) and (bus := getattr(state, "replication", None)):
            bus.delivered(owner)
        # A buffered send can succeed after a tab has gone away. Consume
        # disconnects before doing more market and wallet work for it.
        delay = max(0.1, interval - (asyncio.get_running_loop().time() - started))
        interval = 1
        try:
            async with asyncio.timeout(delay):
                while True:
                    if (await socket.receive())["type"] == "websocket.disconnect":
                        return
        except TimeoutError:
            continue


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


async def trade_slot(request: Request):
    async with request.app.state.workspace_limits.trading():
        require_primary(request.app.state)
        yield


@trading.get("/commands/{request_id}", dependencies=[Depends(private)])
async def command_status(request: Request, request_id: UUID) -> dict:
    """Absence is inconclusive. An in-flight command may still commit after this read."""
    state = request.app.state
    proof = RequestIdentity(request)
    identity = proof.identity
    if identity:
        checked = await state.order_reads.lookup(*identity, request_id)
        if checked is not None:
            _confirm_session(request, proof, checked.expires)
            require_primary(state)
            return command_receipts.status(identity[0], request_id, checked.entry)
    async with state.workspace_limits.trading(), state.db.session_factory() as db:
        require_primary(state)
        owner = await access.interactive(db, await resolve_user(request, db), request)
        entry = await command_receipts.lookup(db, owner.id, request_id)
        return command_receipts.status(owner.id, request_id, entry)


class ResolveCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: UUID


@router.post("/commands/{request_id}/resolve", dependencies=[Depends(private)])
async def resolve_command(request: Request, request_id: UUID, payload: ResolveCommand) -> dict:
    """Explicitly retire a missing request, or return the winning immutable receipt."""
    state = request.app.state
    try:
        async with asyncio.timeout(3), state.workspace_limits.trading(), state.db.session_factory() as db:
            require_primary(state)
            owner = await access.interactive(db, await resolve_user(request, db), request)
            if payload.owner != owner.id:
                raise APIError("forbidden", "Account changed", 403)
            access.check_order_quota(state, owner.id)
            return await command_receipts.resolve(db, owner.id, request_id)
    except TimeoutError as exc:
        raise APIError("command_pending", "Original command still pending. Check again.", 409) from exc


@trading.get("/portfolio", response_model=dict)
async def wallet(request: Request) -> Response:
    async with trading_session(request, "portfolio") as (exchange, user, locked):
        data = await observed_portfolio(exchange, locked=locked, history_cache=request.app.state.portfolio_history)
        data["user"] = {"id": str(user.id), "email": user.email, "created_at": user.created_at.isoformat(),
                        "is_admin": user.is_admin}
    return Response(orjson.dumps(data), media_type="application/json", headers={"Cache-Control": "private, no-store"})


@router.get("/messages")
async def messages(
    response: Response, category: Literal["all", "price", "risk", "trade", "option"] = "all",
    unread: bool = False, before: int | None = Query(None, gt=0, le=2**63 - 1),
    exchange: Exchange = Depends(_exchange),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    return await inbox.messages(exchange, category, unread, before)


@router.get("/mobile/quick", dependencies=[Depends(private)])
async def quick_settings(owner: Owner, db: DB) -> dict:
    return await preferences.quick(db, owner.id)


@router.put("/mobile/quick", dependencies=[Depends(private)])
async def save_quick_settings(payload: QuickRequest, owner: Owner, db: DB) -> dict:
    values = await preferences.save_revision(db, MobileQuickPreference, owner.id, **payload.model_dump())
    return dict(owner=payload.owner, **values)


@router.put("/messages/preferences", dependencies=[Depends(private)])
async def notification_settings(payload: NotificationRequest, owner: Owner, exchange: Exchange = Depends(_exchange)) -> dict:
    return await inbox.save_preferences(exchange, **payload.model_dump())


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


@router.get("/history.csv", dependencies=[Depends(export_slot)])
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


def _confirm_session(request, proof, expires):
    if expires <= access.now() or not proof.valid(request):
        raise invalid_credentials()
    request.state.exchange_session_id = proof.identity[1]


@trading.post("/orders")
async def place(request: Request, payload: Annotated[Spot | Futures | Options, Field(discriminator="product")]) -> dict:
    state = request.app.state
    # Only use this identity as a hint. A queued write authenticates afresh.
    proof = RequestIdentity(request) if payload.request_id in state.order_reads.commands else None
    if proof and (identity := proof.identity):
        checked = await state.order_reads.check(*identity, payload.request_id)
        if checked is not None:
            _confirm_session(request, proof, checked.expires)
            require_primary(state)
            access.check_order_quota(state, identity[0])
            return await submit_local_order(request, payload, None, previous=checked.entry)

    async with trading_session(request, "order") as (exchange, _, _):
        return await submit_local_order(request, payload, exchange)


async def submit_local_order(request: Request, payload: Spot | Futures | Options, exchange: Exchange | None,
                             *, previous: Entry | command_receipts.Snapshot | None = None) -> dict:
    """Both HTTP adapters provide an independently authenticated, rate-limited owner."""
    state = request.app.state
    fields = payload.model_dump(mode="json", exclude={"request_id"}, exclude_none=True)
    if isinstance(payload, Spot):
        fields.setdefault("limit_price", None)  # V1 idempotency payload
    if isinstance(payload, Options):
        if payload.duration not in (timed_options.DURATIONS if payload.stake_usdt is not None else PREMIUM_RATES):
            raise APIError("invalid_duration", "Unsupported expiry")
        if payload.stake_usdt is None:
            fields.setdefault("offset_ticks", 0)  # Preserve historical command receipts.
    with state.telemetry.operation("order.execute"):
        if previous is not None:
            command_receipts.verify_intent(previous, {**fields, "action": "place"})
            result = command_receipts.receipt(previous, replayed=True)
            state.order_reads.recovered += 1
        else:
            assert exchange is not None
            result = await orders_for(exchange, "local").place(payload.request_id, fields)
            state.order_reads.remember(exchange.user_id, payload.request_id)
        if "order_sample" in request.scope:
            request.scope["order_sample"]["replayed"] = result.get("replayed")
        return result


@trading.post("/orders/{order_id}/cancel")
async def cancel(request: Request, order_id: UUID, payload: Command) -> dict:
    async with trading_session(request, "cancel") as (exchange, _, _):
        return await orders_for(exchange, "local").cancel(order_id, request_id=payload.request_id)


@router.post("/orders/{order_id}/replace")
async def replace_limit(request: Request, order_id: UUID, payload: ReplaceLimit) -> dict:
    fields = payload.model_dump(exclude={"request_id"})
    async with trading_session(request, "replace") as (exchange, _, _):
        return await exchange.execute(payload.request_id, dict(action="replace", id=str(order_id), **fields))


@router.post("/orders/{order_id}/close", dependencies=[Depends(_limit_orders)])
async def close(order_id: UUID, payload: Close, exchange: Exchange = Depends(_exchange)) -> dict:
    return await close_local_order(order_id, payload, exchange)


async def close_local_order(order_id: UUID, payload: Close, exchange: Exchange) -> dict:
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
