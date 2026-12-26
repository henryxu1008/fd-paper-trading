"""Paper order execution: SIM fill calculation + Postgres ledger.

The ``PaperExecutionService`` is the bridge between the API and the ledger:
- It asks the market-data provider for a quote and instrument.
- It uses ``SimFillEngine`` (pure-Python arithmetic against the single quote)
  to compute fills.
- It applies fills to the PostgreSQL ledger (positions, balances, fill events).

Account isolation lives in Postgres (per ``account_id``); concurrent orders on
the same account are serialized by the caller holding a ``FOR UPDATE`` row lock
on the account, so read-modify-write on cash/positions cannot race.
"""

import time
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession

from ..marketdata import MarketDataProvider, Quote
from ..marketdata.provider import (
    AssetClass,
    Instrument,
    SettlementRule,
    TradingCalendar,
)
from ..persistence.models import (
    PAPER_EXECUTION_MODES,
    Account,
    BalanceTransaction,
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    group_config,
)
from ..persistence.repositories import (
    OrderRepository,
    PositionLotRepository,
    PositionRepository,
    UserRepository,
)
from .costs import CostModel, apply_costs
from .fill_engine import FillResult, SimFillEngine
from .lots import available, consume_fifo, new_lot
from .positions import apply_average_fill

# How old a quote may be and still be traded against. Daily-close-derived quotes
# (``fd_open_data``) stay valid through a weekend or a short holiday, so the
# bound is ~one trading day of calendar slack rather than 24h sharp. A quote
# whose source did not stamp ``ts_event`` (0 = unknown) is never treated as
# stale: only some providers stamp it, and rejecting on "unknown" would reject
# every simulated/derived quote.
MAX_QUOTE_AGE_SECONDS = 4 * 24 * 60 * 60


class OrderSubmission(NamedTuple):
    """Whether this transaction produced a new order and should publish it."""

    order: Order
    created: bool


class OrderRejected(Exception):
    """Raised when an order cannot be accepted/filled for a business reason."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class _TokenBucket:
    __slots__ = ("rate", "burst", "tokens", "ts")

    def __init__(self, rate: float, burst: float) -> None:
        self.rate = rate
        self.burst = burst
        self.tokens = float(burst)
        self.ts = time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.ts) * self.rate)
        self.ts = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class RateLimiter:
    """Per-account token buckets, LRU-bounded.

    ponytail: in-memory only; swap for Redis if the app ever runs multiple
    workers (in-process limits would not be shared).
    """

    def __init__(self, rate: float, burst: float, max_accounts: int = 10_000) -> None:
        self.rate = rate
        self.burst = burst
        self.max_accounts = max_accounts
        self._buckets: OrderedDict[uuid.UUID, _TokenBucket] = OrderedDict()

    def allow(self, account_id: uuid.UUID) -> bool:
        bucket = self._buckets.get(account_id)
        if bucket is None:
            if len(self._buckets) >= self.max_accounts:
                self._buckets.popitem(last=False)
            bucket = _TokenBucket(self.rate, self.burst)
            self._buckets[account_id] = bucket
        self._buckets.move_to_end(account_id)
        return bucket.allow()


class PaperExecutionService:
    def __init__(
        self,
        provider: MarketDataProvider,
        fill_engine: SimFillEngine | None = None,
        rate_limit_per_second: float = 0,
        rate_limit_burst: float = 20,
        max_quote_age_seconds: float = MAX_QUOTE_AGE_SECONDS,
        cost_model: CostModel | None = None,
    ) -> None:
        self.provider = provider
        self.fill_engine = fill_engine or SimFillEngine()
        self.max_quote_age_seconds = max_quote_age_seconds
        # Paper accounts pay A-share fees by default (change
        # paper-fees-and-t1-settlement): a zero-cost paper account makes every
        # comparison against a fee-modelling backtest optimistic by construction.
        # Slippage defaults to 0 here, unlike the backtest: a paper fill already
        # executes against the real bid/ask spread, and adding a modelled 5bps on
        # top would charge the same friction twice *and* move the recorded fill
        # price away from the quote the user saw. Commission and stamp tax have no
        # such natural proxy and are charged.
        self.cost_model = cost_model or CostModel(enabled=True, slippage_bps=Decimal(0))
        self.rate_limiter = (
            RateLimiter(rate_limit_per_second, rate_limit_burst)
            if rate_limit_per_second > 0
            else None
        )

    async def place_order(
        self,
        session: AsyncSession,
        account: Account,
        symbol: str,
        side: str,
        order_type: str,
        quantity: Decimal,
        limit_price: Decimal | None = None,
        client_order_id: str | None = None,
        strategy_run_id: uuid.UUID | None = None,
        stop_price: Decimal | None = None,
        trade_date=None,
        execution_mode: str = "paper",
    ) -> Order:
        result = await self.submit_order(
            session, account, symbol, side, order_type, quantity, limit_price, client_order_id,
            strategy_run_id=strategy_run_id, stop_price=stop_price, trade_date=trade_date, execution_mode=execution_mode,
        )
        return result.order

    async def submit_order(
        self, session: AsyncSession, account: Account, symbol: str, side: str, order_type: str,
        quantity: Decimal, limit_price: Decimal | None = None, client_order_id: str | None = None,
        *, strategy_run_id: uuid.UUID | None = None, stop_price: Decimal | None = None,
        trade_date=None, execution_mode: str = "paper",
    ) -> OrderSubmission:
        if execution_mode not in PAPER_EXECUTION_MODES:
            raise OrderRejected("paper_only", "The simulator only accepts paper orders")
        candidate = Order(
            account_id=account.id, user_id=account.user_id, symbol=symbol, side=side,
            order_type=order_type, quantity=quantity, limit_price=limit_price, stop_price=stop_price,
            client_order_id=client_order_id, strategy_run_id=strategy_run_id, execution_mode=execution_mode,
        )
        existing = await self._accepted(session, candidate)
        if existing is not None:
            return OrderSubmission(existing, created=False)
        placed = await self._execute(session, account, candidate, trade_date)
        return OrderSubmission(placed, created=True)

    @staticmethod
    async def _accepted(session: AsyncSession, candidate: Order) -> Order | None:
        """Resolve retries under the account lock before any ledger changes."""
        if candidate.client_order_id is None:
            return None
        existing = await OrderRepository(session).get_by_client_order_id(
            candidate.account_id, candidate.client_order_id
        )
        if existing is None:
            return None
        if not existing.is_paper or (existing.execution_mode or "paper") != candidate.execution_mode:
            raise OrderRejected("execution_mode_conflict", "Client order ID belongs to a different execution mode")
        # The same key cannot cross from POST to PATCH or amend a different
        # original, even when both happen to have identical effective prices.
        fields = ("user_id", "replaces_order_id", "strategy_run_id", "symbol", "side",
                  "order_type", "quantity", "limit_price", "stop_price")
        if any(getattr(existing, key) != getattr(candidate, key) for key in fields):
            raise OrderRejected("idempotency_conflict", "Client order ID belongs to another order request")
        return existing

    async def _execute(self, session: AsyncSession, account: Account, order: Order, trade_date=None) -> Order:
        symbol, side, order_type = order.symbol, order.side, order.order_type
        quantity, limit_price, stop_price = order.quantity, order.limit_price, order.stop_price
        execution_mode = order.execution_mode
        if self.rate_limiter is not None and not self.rate_limiter.allow(account.id):
            raise OrderRejected("rate_limited", "Order rate limit exceeded")

        # Group limits belong here, not in the strategy routes: the routes only
        # guard strategy creation, so a direct POST /orders used to bypass both
        # the symbol allowlist and the daily cap entirely — an operator who set
        # them in the admin panel believed they bound.
        await self._enforce_group_limits(session, account, symbol)

        instrument = self.provider.get_instrument(symbol)
        if instrument is None:
            raise OrderRejected("unknown_instrument", f"No instrument for symbol '{symbol}'")

        self._assert_asset_class_allowed(account, instrument)
        if execution_mode == "paper_live" and getattr(self.provider, "is_simulated", False):
            raise OrderRejected(
                "paper_live_requires_real_data",
                "paper-on-real-venue mode requires a real market-data provider",
            )
        provenance = self._provenance(execution_mode)
        quantity = self._quantize_quantity(instrument, quantity)
        self._assert_session_open(instrument, order_type)

        quote = await self.provider.get_quote(symbol)
        if quote is None:
            raise OrderRejected("no_quote", f"No live quote for '{symbol}'")
        self._require_fresh_quote(symbol, quote)

        # Stop-order validation (design: 疯狂组合在入口拒绝).
        if order_type in (OrderType.STOP, OrderType.STOP_LIMIT):
            if stop_price is None:
                raise OrderRejected(
                    "invalid_stop", "stop_price is required for STOP/STOP_LIMIT orders"
                )
            if order_type == OrderType.STOP_LIMIT and limit_price is None:
                raise OrderRejected(
                    "invalid_stop", "limit_price is required for STOP_LIMIT orders"
                )
            # Sensible trigger/fill relationship (spec: a sell stop-limit with
            # limit_price > stop_price can never fill sensibly -> rejected).
            if order_type == OrderType.STOP_LIMIT:
                if side == OrderSide.SELL and limit_price > stop_price:
                    raise OrderRejected(
                        "invalid_stop",
                        "sell stop-limit requires limit_price <= stop_price",
                    )
                if side == OrderSide.BUY and limit_price < stop_price:
                    raise OrderRejected(
                        "invalid_stop",
                        "buy stop-limit requires limit_price >= stop_price",
                    )

        # Buying power is checked here and again at stop-trigger time (the cash
        # may have gone elsewhere between placement and trigger) — same helper,
        # so the two paths cannot drift.
        self._check_buying_power(
            account, side, order_type, quantity, limit_price, stop_price, quote,
            instrument,
        )
        await self._check_position_cap(
            session, account, instrument.symbol_id, side, quantity, quote
        )

        instrument_id = instrument.symbol_id  # e.g. "AAPL.SIM"
        order.instrument_id = instrument_id
        order.asset_class = instrument.asset_class.value
        order.quote_currency = instrument.quote_currency
        order.settlement_rule = instrument.settlement_rule.value
        order.quantity = quantity
        order.status = OrderStatus.PENDING
        # The PENDING row and the fill are one atomic unit: a rejection inside
        # _apply_fill (T+1 / oversell) must not leave a never-filled order
        # behind, because PENDING counts toward the open-order and daily caps
        # and the runner commits after catching the rejection.
        try:
            async with session.begin_nested():
                session.add(order)
                await session.flush()

                result = self.fill_engine.compute_fill(
                    quote, side, order_type, quantity, limit_price, stop_price
                )

                if result.fills:
                    for price, qty in result.fills:
                        await self._apply_fill(
                            session, account, order, instrument_id, symbol, side, qty, price,
                            trade_date=trade_date, instrument=instrument, provenance=provenance,
                        )
                    order.filled_quantity = result.filled_quantity
                    order.avg_fill_price = result.avg_fill_price
                    order.status = (
                        OrderStatus.FILLED
                        if result.filled_quantity >= quantity
                        else OrderStatus.PARTIALLY_FILLED
                    )
                    if order_type in (OrderType.STOP, OrderType.STOP_LIMIT):
                        # A stop whose trigger condition already holds at placement
                        # (quote gapped through the stop) fires immediately — recorded
                        # as triggered, never as "resting then magic-filled".
                        from datetime import datetime, timezone

                        order.triggered_at = datetime.now(timezone.utc)
                elif result.status == "OPEN":
                    order.status = OrderStatus.OPEN  # resting limit / untriggered stop
                else:
                    order.status = OrderStatus.REJECTED
                    order.reject_reason = "execution engine rejected order"

                await session.flush()
        except OrderRejected:
            # Savepoint rollback expunged the order and expired the account;
            # expire_on_commit=False means callers (the strategy runner reuses
            # this object across signals) would otherwise trust stale cash.
            await session.refresh(account)
            raise
        return order

    async def _check_position_cap(
        self,
        session: AsyncSession,
        account: Account,
        instrument_id: str,
        side: str,
        quantity: Decimal,
        quote: Quote,
    ) -> None:
        """Reject a BUY that would push one position's notional past the group cap.

        ``max_position_value`` is opt-in (None = unlimited), so a group that
        never sets it is unaffected. Exposure is marked at the ask — the same
        conservative price ``_check_buying_power`` uses for a buy. SELLs reduce
        exposure and are never capped.
        """
        if side != OrderSide.BUY:
            return
        user = await UserRepository(session).get_by_id(account.user_id)
        cap = group_config(user, "max_position_value")
        if cap is None:
            return
        position = await PositionRepository(session).get(account.id, instrument_id)
        current_qty = position.quantity if position is not None else Decimal("0")
        projected = (current_qty + quantity) * quote.ask
        if projected > Decimal(str(cap)):
            raise OrderRejected(
                "position_cap_exceeded",
                f"Resulting position value {projected:.2f} exceeds the group cap {cap}",
            )

    async def _enforce_group_limits(
        self, session: AsyncSession, account: Account, symbol: str
    ) -> None:
        """Apply the user's group allowlist and daily order cap to one order.

        Both are read from the group the account's owner belongs to. A user with
        no group (or a group that sets neither) is unrestricted, which is the
        documented default: ``allowed_symbols=None`` means "no allowlist".

        The cap counts by account, not by run: an account has exactly one owner,
        so this is the per-user-per-day figure the admin panel promises. Runs
        are still free to place up to the cap between them.
        """
        user = await UserRepository(session).get_by_id(account.user_id)
        if user is None:
            return

        allowed = group_config(user, "allowed_symbols")
        if allowed is not None and symbol not in allowed:
            raise OrderRejected(
                "symbol_not_allowed",
                f"Symbol {symbol} is not in your group's allowed symbols",
            )

        # Resting-order cap: bounds the non-terminal book, independent of the
        # daily cap below (so it must run before the early return on an unset
        # max_orders_per_day). An amended order's old row is CANCELLED and
        # flushed before place_order re-counts, so an amend at the cap is not
        # rejected spuriously.
        max_open = group_config(user, "max_open_orders")
        if max_open is not None:
            active = await OrderRepository(session).list_active_for_account(
                account.id, account.user_id
            )
            if len(active) >= int(max_open):
                raise OrderRejected(
                    "open_order_cap",
                    f"Open-order cap of {max_open} reached for this account",
                )

        max_per_day = group_config(user, "max_orders_per_day")
        if max_per_day is None:
            return
        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        placed_today = await OrderRepository(session).count_for_account(
            account.id, day_start
        )
        if placed_today >= int(max_per_day):
            raise OrderRejected(
                "daily_order_cap",
                f"Daily order cap of {max_per_day} reached for this account",
            )

    def _check_buying_power(
        self,
        account: Account,
        side: str,
        order_type: str,
        quantity: Decimal,
        limit_price: Decimal | None,
        stop_price: Decimal | None,
        quote: Quote,
        instrument: Instrument | None,
    ) -> None:
        """Reject a buy the account's cash cannot cover (no margin, paper only).

        A market or crossing-limit buy fills at the ask; a resting limit buy
        reserves buying power at its limit price; a stop buy reserves at the
        reachable price `max(stop_price, ask)` — the same `quote.ask` the
        gap-aware fill engine uses for stop buys, so a gap-up fill cannot exceed
        the reservation. (`quote.bid` is the sell-side counterpart used by the
        fill engine; sells have no cash buying-power check.) Shared by order
        placement and stop-trigger evaluation so both price the same way.

        Cash is single-currency, so a quote in another currency cannot be
        compared to it. Reject rather than inventing an FX rate (asset-classes:
        no unstated FX, no untyped mixed total).
        """
        if side != OrderSide.BUY:
            return
        if instrument is not None and instrument.quote_currency != account.currency:
            raise OrderRejected(
                "currency_mismatch",
                f"Account cash is {account.currency} but {instrument.symbol} "
                f"quotes in {instrument.quote_currency}; cross-currency orders "
                f"are not supported",
            )
        if (
            order_type == OrderType.LIMIT
            and limit_price is not None
            and limit_price < quote.ask
        ):
            ref_price = limit_price  # resting limit
        elif order_type in (OrderType.STOP, OrderType.STOP_LIMIT):
            if stop_price is None:
                ref_price = quote.ask
            else:
                # Same field as SimFillEngine's STOP buy fill: max(stop, ask).
                ref_price = max(stop_price, quote.ask)
        else:
            ref_price = quote.ask  # market or crossing limit
        # Require cash for the *cost-inclusive* amount: slippage lifts the price
        # and commission is charged on top, so checking quantity × raw price lets
        # a fill that fits at the raw price drive cash negative the moment fees
        # land — a state the paper ledger must never reach (design D7).
        cost = apply_costs(
            side=OrderSide.BUY, quantity=quantity, price=ref_price,
            model=self.cost_model,
            asset_class=instrument.asset_class.value if instrument else "cn_equity",
        )
        if account.cash_balance < -cost.cash_delta:
            raise OrderRejected(
                "insufficient_buying_power", "Not enough cash for this order"
            )

    def _quote_age_seconds(self, quote: Quote, now: float | None = None) -> float | None:
        """Age of the quote in seconds, or None when the source did not stamp it.

        ``Quote.ts_event`` defaults to 0 and only some providers set it; 0 or a
        negative value means "unknown", and unknown is never treated as stale —
        doing so would reject every provider that does not stamp a timestamp.
        """
        if quote.ts_event is None or quote.ts_event <= 0:
            return None
        return (time.time() if now is None else now) - quote.ts_event

    def _is_stale_quote(self, quote: Quote) -> bool:
        age = self._quote_age_seconds(quote)
        return age is not None and age > self.max_quote_age_seconds

    def _require_fresh_quote(self, symbol: str, quote: Quote) -> None:
        age = self._quote_age_seconds(quote)
        if age is not None and age > self.max_quote_age_seconds:
            raise OrderRejected(
                "stale_quote",
                f"Quote for '{symbol}' is {age / 86400:.1f} days old "
                f"(max {self.max_quote_age_seconds / 86400:.1f}); refusing to trade",
            )

    def _provenance(self, execution_mode: str) -> str:
        """Record the market data source of a paper fill."""
        if execution_mode == "paper_live":
            return "paper_on_real_market"
        return "synthetic" if getattr(self.provider, "is_simulated", False) else "paper_on_real_market"

    def _assert_asset_class_allowed(self, account: Account, instrument: Instrument) -> None:
        declared = account.asset_classes
        if declared and instrument.asset_class.value not in declared:
            raise OrderRejected(
                "asset_class_not_allowed",
                f"Account does not trade {instrument.asset_class.value} "
                f"(declared: {', '.join(declared)})",
            )

    def _quantize_quantity(self, instrument: Instrument, quantity: Decimal) -> Decimal:
        """Reject a quantity that is not a positive multiple of the size increment."""
        if quantity <= 0:
            raise OrderRejected("invalid_quantity", "quantity must be positive")
        inc = instrument.size_increment
        if inc > 0 and quantity % inc != 0:
            raise OrderRejected(
                "invalid_quantity",
                f"quantity must be a multiple of {inc} for {instrument.symbol_id}",
            )
        return quantity

    def _assert_session_open(self, instrument: Instrument, order_type: str) -> None:
        """Market orders for session-bound instruments are refused when closed.

        Resting limit/stop orders are accepted; they are evaluated when the
        next quote arrives (the source's coverage decides whether one does).
        """
        if instrument.trading_calendar is not TradingCalendar.EXCHANGE_SESSIONS:
            return
        if order_type != OrderType.MARKET:
            return
        from ..marketdata.sessions import is_market_open

        if not is_market_open(instrument):
            raise OrderRejected(
                "market_closed",
                f"{instrument.symbol_id} is outside its trading session",
            )

    @staticmethod
    def _quantize_price(instrument: Instrument, price: Decimal) -> Decimal:
        tick = instrument.price_tick
        if tick <= 0:
            return price
        q = (price / tick).to_integral_value(rounding="ROUND_HALF_UP") * tick
        if q <= 0:
            raise OrderRejected(
                "invalid_price",
                f"Fill price quantizes to zero at tick {tick} for {instrument.symbol_id}",
            )
        return q

    async def evaluate_open_stops(
        self,
        session: AsyncSession,
        account: Account,
        symbol: str | None = None,
    ) -> list[Order]:
        """Evaluate every resting STOP/STOP_LIMIT order of one account against
        fresh quotes (design: 触发评估挂在"新报价到达"时点).

        Called whenever a new quote arrives for a symbol (order placement on
        that symbol, a run tick, or a realtime quote broadcast). A triggered
        STOP fills at its stop price through the same ledger path as any other
        fill, so it inherits the same constraints as a freshly placed order:

        - a stale quote is skipped (an old price must not trigger a stop);
        - buys are re-checked against the cash actually available at trigger
          time, at the price the trigger would fill at;
        - sells are bounded by the quantity actually held (``_apply_fill``).

        A trigger that fails a check is recorded REJECTED with the reason —
        never "triggered implies filled".
        """
        from datetime import datetime, timezone

        from sqlalchemy import select

        stmt = (
            select(Order)
            .where(
                Order.account_id == account.id,
                Order.is_paper,
                Order.status == OrderStatus.OPEN,
                Order.order_type.in_([OrderType.STOP, OrderType.STOP_LIMIT]),
            )
            .with_for_update()
        )
        if symbol is not None:
            stmt = stmt.where(Order.symbol == symbol)
        stops = (await session.execute(stmt)).scalars().all()
        triggered_orders: list[Order] = []
        for order in stops:
            quote = await self.provider.get_quote(order.symbol)
            if quote is None:
                continue  # no fresh quote: nothing to evaluate against
            if self._is_stale_quote(quote):
                continue  # an old price must not trigger (see MAX_QUOTE_AGE_SECONDS)
            # Record the trigger moment *only* when the stop condition actually
            # holds. `result.status == "OPEN"` cannot carry this: the engine uses
            # OPEN for both "condition not met, still resting" and "triggered but
            # the limit has not crossed". Stamping on OPEN marked every resting
            # stop as triggered, and the next evaluation — feeding that stamp back
            # as `triggered=True` — skips the condition check and fills a STOP at
            # its stop price (or a STOP_LIMIT by its limit rule) although the
            # price never crossed. Measured 2026-11-13: bid 269.95, stop 268.95,
            # an unrelated limit order on the same symbol → the stop filled at
            # 268.95 and the position vanished.
            if order.triggered_at is None and self.fill_engine.trigger_condition_met(
                quote, order.side, order.stop_price
            ):
                order.triggered_at = datetime.now(timezone.utc)
            # Compute the fill *after* stamping, so a stop triggered on this very
            # evaluation is judged as triggered (STOP fills; STOP_LIMIT keeps
            # resting as a limit until its limit crosses).
            result = self.fill_engine.compute_fill(
                quote,
                order.side,
                order.order_type,
                order.quantity,
                order.limit_price,
                order.stop_price,
                triggered=order.triggered_at is not None,
            )
            if result.fills:
                try:
                    # The cash a stop was placed against may be gone by the time
                    # it triggers; the same check as placement, at trigger price.
                    instrument = self.provider.get_instrument(order.symbol)
                    self._check_buying_power(
                        account, order.side, order.order_type, order.quantity,
                        order.limit_price, order.stop_price, quote, instrument,
                    )
                    for price, qty in result.fills:
                        await self._apply_fill(
                            session, account, order, order.instrument_id,
                            order.symbol, order.side, qty, price,
                            instrument=instrument,
                        )
                except OrderRejected as exc:
                    # The trigger is real but unfillable: record why, keep the
                    # ledger untouched beyond the failure (single-fill engine).
                    order.status = OrderStatus.REJECTED
                    order.reject_reason = f"{exc.code}: {exc.message}"
                    order.filled_quantity = Decimal("0")
                    order.avg_fill_price = None
                    await session.flush()
                    continue
                order.filled_quantity = result.filled_quantity
                order.avg_fill_price = result.avg_fill_price
                order.status = (
                    OrderStatus.FILLED
                    if result.filled_quantity >= order.quantity
                    else OrderStatus.PARTIALLY_FILLED
                )
                triggered_orders.append(order)
            # Untriggered / triggered-but-resting stop-limits keep OPEN.
        if triggered_orders:
            await session.flush()
        return triggered_orders

    async def cancel_order(self, session: AsyncSession, order: Order) -> Order:
        # A stop trigger can be racing on this row; re-read it under the row
        # lock so the status check sees whichever terminal state won.
        order = await session.get(
            Order, order.id, with_for_update=True, populate_existing=True
        )
        if not order.is_paper:
            raise OrderRejected("paper_only", "Cancel non-paper orders at their venue and verify the result")
        if order.status not in (
            OrderStatus.PENDING,
            OrderStatus.SUBMITTED,
            OrderStatus.OPEN,
            OrderStatus.PARTIALLY_FILLED,
        ):
            raise OrderRejected(
                "not_cancellable", f"Order in status {order.status} cannot be cancelled"
            )
        order.status = OrderStatus.CANCELLED
        await session.flush()
        return order

    async def replace_order(
        self,
        session: AsyncSession,
        account: Account,
        order: Order,
        *,
        quantity: Decimal | None = None,
        limit_price: Decimal | None = None,
        stop_price: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> Order:
        result = await self.submit_replacement(
            session, account, order, quantity=quantity, limit_price=limit_price,
            stop_price=stop_price, client_order_id=client_order_id,
        )
        return result.order

    async def submit_replacement(
        self, session: AsyncSession, account: Account, order: Order, *,
        quantity: Decimal | None = None, limit_price: Decimal | None = None,
        stop_price: Decimal | None = None, client_order_id: str | None = None,
    ) -> OrderSubmission:
        """Amend a resting order by cancelling it and placing a replacement.

        SIM v1 has no native amend, so "modify" is cancel + re-place on the same
        account/symbol/side/order_type carrying the new parameters. Both steps
        share the caller's transaction: a rejected replacement rolls the cancel
        back too, so the book never ends up with neither order. Only fully
        resting (``OPEN``) orders are amendable — partial-fill size arithmetic
        is deliberately out of scope.
        """
        # Same lock as cancel: a competing trigger must be visible before we
        # decide this order is still amendable.
        order = await session.get(
            Order, order.id, with_for_update=True, populate_existing=True
        )
        if not order.is_paper:
            raise OrderRejected("paper_only", "Modify non-paper orders at their venue")
        if order.account_id != account.id or order.user_id != account.user_id:
            raise OrderRejected("not_modifiable", "The order does not belong to this account")
        candidate = Order(
            account_id=account.id, user_id=order.user_id, replaces_order_id=order.id,
            client_order_id=client_order_id, execution_mode=order.execution_mode or "paper",
            strategy_run_id=order.strategy_run_id, symbol=order.symbol, side=order.side,
            order_type=order.order_type, quantity=quantity if quantity is not None else order.quantity,
            limit_price=limit_price if limit_price is not None else order.limit_price,
            stop_price=stop_price if stop_price is not None else order.stop_price,
        )
        existing = await self._accepted(session, candidate)
        if existing is not None:
            return OrderSubmission(existing, created=False)
        if order.status != OrderStatus.OPEN:
            raise OrderRejected(
                "not_modifiable",
                f"Only OPEN (resting, unfilled) orders can be modified; status is {order.status}",
            )
        # Preserve the original even if a service caller catches a rejection
        # and commits other work in the outer transaction.
        async with session.begin_nested():
            await self.cancel_order(session, order)
            replacement = await self._execute(session, account, candidate)
            if replacement.status == OrderStatus.REJECTED:
                raise OrderRejected("not_modifiable", "The replacement was rejected")
            return OrderSubmission(replacement, created=True)

    async def _apply_fill(
        self,
        session: AsyncSession,
        account: Account,
        order: Order,
        instrument_id: str,
        symbol: str,
        side: str,
        qty: Decimal,
        price: Decimal,
        trade_date=None,
        instrument: Instrument | None = None,
        provenance: str | None = None,
    ) -> None:
        if not order.is_paper:
            raise OrderRejected("paper_only", "The simulator cannot fill a non-paper order")
        position = await PositionRepository(session).get(account.id, instrument_id)
        lots = await PositionLotRepository(session).list_for(account.id, instrument_id)
        # The trading day a fill belongs to. For a live order it is the wall
        # clock; a paper run replaying historical bars passes the bar's date, so
        # T+1 is measured across *trading* days rather than across wall-clock
        # days that all look like "today" during a backfill. Same value drives
        # both the lot's open date and the sellability comparison, so they cannot
        # disagree.
        trade_day = trade_date or datetime.now(UTC).date()

        # Fees and the effective (slippage-adjusted) price (change
        # paper-fees-and-t1-settlement). The fill price the engine produced is the
        # reference; the cost model turns it into what actually changes cash.
        if instrument is not None:
            price = self._quantize_price(instrument, price)
        fill_cost = apply_costs(
            side=side, quantity=qty, price=price, model=self.cost_model,
            asset_class=(
                instrument.asset_class.value if instrument is not None
                else order.asset_class
            ),
        )
        effective_price = fill_cost.effective_price

        # Nothing is sold that is not available to sell: paper trading is
        # cash-only and long-only, so a sell is always a reduction; T+1 further
        # restricts it to shares opened before today. Enforced here (the single
        # ledger entry point) so order placement and stop triggers alike inherit
        # the bound. A position with no lots at all predates lots and is fully
        # sellable (design D5) — freezing every existing account would be the
        # migration cost paid by the user.
        settlement = (
            instrument.settlement_rule
            if instrument is not None
            else (SettlementRule(order.settlement_rule) if order.settlement_rule else SettlementRule.T1)
        )
        if side == OrderSide.SELL:
            held = position.quantity if position is not None else Decimal("0")
            sellable = available(lots, trade_day) if lots else held
            if qty > sellable:
                raise OrderRejected(
                    "insufficient_position",
                    f"Cannot sell {qty} {symbol}: only {sellable} available "
                    f"({held} held; same-day buys are not sellable under T+1)",
                )
        if position is None:
            position = Position(
                account_id=account.id,
                instrument_id=instrument_id,
                symbol=symbol,
                asset_class=(instrument.asset_class.value if instrument else order.asset_class),
                quote_currency=(instrument.quote_currency if instrument else order.quote_currency),
                settlement_rule=settlement.value,
                quantity=Decimal("0"),
                avg_price=Decimal("0"),
                realized_pnl=Decimal("0"),
            )
            session.add(position)
            await session.flush()

        # Realized PnL comes from which lots were consumed (FIFO), not from the
        # averaged position (change paper-fees-and-t1-settlement, design D6). On
        # a buy it is zero; on a sell it is Σ (effective_price - lot cost) × taken,
        # minus this sell's own commission and stamp tax.
        realized: Decimal | None = Decimal(0)
        if side == OrderSide.SELL and lots:
            consumptions = consume_fifo(
                [self._lot_view(lot) for lot in lots], qty
            )
            realized = sum(
                ((effective_price - c.lot.unit_cost) * c.taken for c in consumptions),
                Decimal(0),
            ) - (fill_cost.commission + fill_cost.stamp_tax)
            # Apply consumption to the ORM rows (the view above is detached).
            remaining = qty
            for lot in lots:
                if remaining <= 0:
                    break
                if lot.remaining <= 0:
                    continue
                take = lot.remaining if lot.remaining <= remaining else remaining
                lot.remaining -= take
                remaining -= take
        elif side == OrderSide.SELL:
            # Legacy position with no lot rows (predates lots, design D5): same
            # caliber as the lot path — gross (effective_price - avg_price) ×
            # qty minus this sell's commission and stamp tax. Leaving 0 here
            # skipped _update_position's fallback and recorded a zero PnL.
            realized = (effective_price - position.avg_price) * qty - (
                fill_cost.commission + fill_cost.stamp_tax
            )
        elif side == OrderSide.BUY:
            # One lot per buy, its unit cost including the buy's commission so a
            # later sell's PnL is net of what it cost to acquire.
            per_share_fee = (
                fill_cost.commission / qty if qty else Decimal(0)
            )
            session.add(new_lot(
                account_id=account.id,
                instrument_id=instrument_id,
                symbol=symbol,
                opened_on=trade_day,
                quantity=qty,
                unit_cost=effective_price + per_share_fee,
                settlement_rule=settlement.value,
            ))

        # The averaged position still drives the positions view; only its realized
        # figure is taken from the FIFO result so the two do not disagree. Take
        # the return value so Fill and Position record the same, resolved number.
        realized = self._update_position(position, side, qty, effective_price, realized)

        account.cash_balance += fill_cost.cash_delta

        session.add(
            Fill(
                order_id=order.id,
                account_id=account.id,
                instrument_id=instrument_id,
                side=side,
                asset_class=(instrument.asset_class.value if instrument else order.asset_class),
                quote_currency=(instrument.quote_currency if instrument else order.quote_currency),
                settlement_rule=settlement.value,
                quantity=qty,
                price=effective_price,
                # 这一笔自己实现的那部分（买入为 0）。落到成交行上，"今日已实现"
                # 才是一条带 ts 的求和；持仓行那个累计值仍按原样维护，两者分工不变。
                realized_pnl=realized,
                provenance=provenance or self._provenance(order.execution_mode or "paper"),
                commission=fill_cost.commission,
                stamp_tax=fill_cost.stamp_tax,
                slippage_cost=fill_cost.slippage_cost,
            )
        )
        session.add(
            BalanceTransaction(
                account_id=account.id,
                type="trade",
                amount=fill_cost.cash_delta,
                balance_after=account.cash_balance,
                reference=str(order.id),
            )
        )
        await session.flush()

    @staticmethod
    def _lot_view(lot) -> "LotLike":  # avoid import cycle in type-only use
        from .lots import LotLike

        return LotLike(
            remaining=lot.remaining,
            unit_cost=lot.unit_cost,
            opened_on=lot.opened_on,
            settlement_rule=lot.settlement_rule or "T+1",
        )

    _update_position = staticmethod(apply_average_fill)
