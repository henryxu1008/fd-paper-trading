"""Transactional paper orders. Each mutation locks the owner's wallet first."""

from collections.abc import Callable
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..api.errors import APIError
from ..execution.fill_engine import SimFillEngine
from ..execution.positions import apply_average_fill
from ..isolated_contract import liquidation_price
from .catalogue import GRANT, LEVERAGES, PAIRS, TICK, Pair
from .market import first_crossing, price_at, quote_at
from .models import Entry, Holding, Trade, Wallet
from .rules import (
    ZERO, cash, contract, futures_payout, margin_cost, option_payout, option_terms, spot_cost,
)

ACTIVE = ("PENDING", "ACTIVE")
MAX_ACTIVE = 100


def resolve_pair(symbol: str) -> Pair:
    pair = PAIRS.get(symbol)
    if pair is None:
        raise APIError("unknown_symbol", "Unknown practice symbol", 404)
    return pair


def _fill(pair: Pair, trade: Trade, ts: int) -> Decimal | None:
    side = "BUY" if trade.side in ("BUY", "LONG") else "SELL"
    result = SimFillEngine().compute_fill(
        quote_at(pair, ts), side, "LIMIT" if trade.limit_price is not None else "MARKET",
        trade.quantity, trade.limit_price,
    )
    return result.avg_fill_price


def _trigger(trade: Trade, now: int) -> int | None:
    pair = PAIRS[trade.symbol]
    if trade.product == "options":
        return trade.expires_at if trade.expires_at is not None and trade.expires_at <= now else None
    if trade.status == "PENDING":
        assert trade.limit_price is not None
        below = trade.side == "BUY"
        half = pair.price(pair.spread_ticks)
        edge = trade.limit_price - half if below else trade.limit_price + half
    else:
        edge = liquidation_price(contract(trade))
        if edge is None:
            return None
        below = trade.side == "LONG"
    return first_crossing(pair, trade.checked_at, now, edge, below=below)


class Exchange:
    def __init__(self, session: AsyncSession, user_id: UUID, clock: Callable[[], int]):
        self.session = session
        self.user_id = user_id
        self.clock = clock

    async def _lock(self) -> tuple[Wallet, int]:
        wallet = await self.session.get(Wallet, self.user_id, with_for_update=True, populate_existing=True)
        if wallet is None:
            await self.session.execute(
                insert(Wallet).values(user_id=self.user_id, available=ZERO, sequence=0)
                .on_conflict_do_nothing(index_elements=[Wallet.user_id])
            )
            wallet = await self.session.get(Wallet, self.user_id, with_for_update=True, populate_existing=True)
        if wallet is None:
            raise RuntimeError("Failed to initialize exchange wallet")
        now = self.clock()
        now -= now % TICK
        if wallet.sequence == 0:
            self._book(wallet, None, "GRANT", GRANT, now)
        return wallet, now

    def _book(
        self, wallet: Wallet, trade: Trade | None, kind: str, amount: Decimal, ts: int,
        *, fee: Decimal | None = None,
    ) -> Entry:
        if wallet.available + amount < 0:
            raise APIError("insufficient_usdt", "Insufficient virtual USDT")
        wallet.available += amount
        wallet.sequence += 1
        entry = Entry(
            user_id=self.user_id, sequence=wallet.sequence, trade_id=trade.id if trade else None,
            kind=kind, amount=amount, balance=wallet.available, occurred_at=ts, fee=fee,
        )
        self.session.add(entry)
        return entry

    async def _holding(self, symbol: str) -> Holding:
        holding = await self.session.get(Holding, (self.user_id, symbol))
        if holding is None:
            holding = Holding(user_id=self.user_id, symbol=symbol, quantity=ZERO, locked=ZERO,
                              cost_basis=ZERO, avg_price=ZERO, realized_pnl=ZERO)
            self.session.add(holding)
        return holding

    async def _spot(self, wallet: Wallet, trade: Trade, now: int, price: Decimal | None) -> Entry:
        pair = PAIRS[trade.symbol]
        buy = trade.side == "BUY"
        holding = await self._holding(pair.symbol)
        pending = trade.status == "PENDING"
        if not pending and not buy and holding.quantity - holding.locked < trade.quantity:
            raise APIError("insufficient_position", "Insufficient unlocked quantity")
        if price is None:
            if pending or trade.limit_price is None:
                raise RuntimeError("The recorded crossing does not match the execution quote")
            trade.status = "PENDING"
            if buy:
                trade.collateral, _ = spot_cost(pair, trade.limit_price, trade.quantity, True)
            else:
                holding.locked += trade.quantity
            return self._book(wallet, trade, "HOLD", -trade.collateral, now)

        net, trade.fee = spot_cost(pair, price, trade.quantity, buy)
        if pending and not buy:
            holding.locked -= trade.quantity
        delta = trade.collateral - net if buy else net
        trade.collateral = ZERO
        trade.status, trade.entry_price, trade.finished_at = "FILLED", price, now
        # Allocate the actual USDT debits, never a rounded per-unit cost times the number
        # of units. The last sale releases the full remaining basis, including residuals.
        realized = ZERO
        if buy:
            holding.cost_basis += net
        else:
            basis = holding.cost_basis if trade.quantity == holding.quantity else cash(
                holding.cost_basis * trade.quantity / holding.quantity
            )
            holding.cost_basis -= basis
            realized = net - basis
        effective = net * pair.quote_per_usdt / trade.quantity
        trade.realized_pnl = apply_average_fill(holding, trade.side, trade.quantity, effective, realized)
        if holding.quantity:
            holding.avg_price = holding.cost_basis * pair.quote_per_usdt / holding.quantity
        return self._book(wallet, trade, trade.side, delta, now, fee=trade.fee)

    async def _place(self, wallet: Wallet, intent: dict, now: int, active_count: int) -> Entry:
        pair = resolve_pair(intent["symbol"])
        qty = Decimal(intent["quantity"])
        if qty <= 0:
            raise APIError("invalid_quantity", "Enter a positive quantity")
        side = intent["side"]
        if not pair.is_open(now) and side != "SELL":
            raise APIError("market_closed", "Only sales and position closures are available during a break", 409)
        trade = Trade(
            id=uuid4(), user_id=self.user_id, symbol=pair.symbol, product=intent["product"],
            side=side, quantity=qty, status="NEW", collateral=ZERO, fee=ZERO,
            created_at=now, checked_at=now,
        )
        if intent.get("limit_price") is not None:
            limit = Decimal(intent["limit_price"])
            if limit <= 0 or limit % pair.price_step:
                raise APIError("invalid_limit", "Price must be a positive multiple of the instrument tick")
            trade.limit_price = limit

        # A crossing limit executes at the better quote. Only a resting order
        # reserves its limit value or needs an outstanding-order slot.
        execution = price_at(pair, now) if trade.product == "options" else _fill(pair, trade, now)
        if active_count >= MAX_ACTIVE and (trade.product != "spot" or execution is None):
            raise APIError("too_many_active", "Close or cancel an order before opening another", 409)
        basis = execution if execution is not None else trade.limit_price
        assert basis is not None
        notional = basis * qty / pair.quote_per_usdt
        if side != "SELL" and notional < 1:
            raise APIError("minimum_order", "Minimum notional is 1 virtual USDT")

        self.session.add(trade)
        if trade.product == "spot":
            await self.session.flush()
            return await self._spot(wallet, trade, now, execution)

        trade.status = "ACTIVE"
        trade.entry_price = basis
        if trade.product == "futures":
            if intent["leverage"] not in LEVERAGES:
                raise APIError("invalid_leverage", "Unsupported practice leverage")
            trade.leverage = intent["leverage"]
            trade.collateral, trade.fee = margin_cost(trade)
            kind = "OPEN"
        else:
            duration = intent["duration"]
            trade.expires_at = now + duration
            if not pair.is_open(trade.expires_at):
                raise APIError("expiry_closed", "Expiry falls outside the practice session", 409)
            trade.strike, trade.collateral = option_terms(
                pair, basis, qty, side, duration, intent["offset_ticks"],
            )
            kind = "PREMIUM"
        await self.session.flush()
        return self._book(wallet, trade, kind, -trade.collateral - trade.fee, now, fee=trade.fee)

    async def _cancel(self, wallet: Wallet, trade: Trade, now: int) -> Entry:
        if trade.status != "PENDING":
            raise APIError("not_pending", "This order is no longer pending", 409)
        if trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            holding.locked -= trade.quantity
        release = trade.collateral
        trade.collateral = ZERO
        trade.status, trade.finished_at = "CANCELLED", now
        return self._book(wallet, trade, "CANCEL", release, now)

    def _settle(self, wallet: Wallet, trade: Trade, ts: int, *, automatic: bool) -> Entry:
        pair = PAIRS[trade.symbol]
        fee = ZERO
        if trade.product == "options" and automatic:
            trade.exit_price = price_at(pair, ts)
            payout = option_payout(trade, trade.exit_price)
            trade.status = "EXPIRED"
        elif trade.product == "futures" and trade.status == "ACTIVE":
            quote = quote_at(pair, ts)
            trade.exit_price = quote.bid if trade.side == "LONG" else quote.ask
            payout, fee = futures_payout(trade, trade.exit_price)
            trade.status = "LIQUIDATED" if automatic else "CLOSED"
            trade.fee += fee
            # Opening fee has already been charged and closing fee deducted from payout.
            trade.realized_pnl = payout - trade.collateral - (trade.fee - fee)
        else:
            raise APIError("not_active", "No active perpetual position", 409)
        if trade.product == "options":
            trade.realized_pnl = payout - trade.collateral
        trade.finished_at = ts
        return self._book(wallet, trade, trade.status, payout, ts, fee=fee)

    async def synchronize(self) -> tuple[Wallet, int, list[Trade]]:
        """Replay all outstanding events in time order while holding the wallet lock."""
        wallet, now = await self._lock()
        trades = (await self.session.scalars(
            select(Trade).where(Trade.user_id == self.user_id, Trade.status.in_(ACTIVE))
            .order_by(Trade.created_at, Trade.id)
        )).all()
        events = []
        remaining = []
        for trade in trades:
            at = _trigger(trade, now)
            if at is None:
                remaining.append(trade)
                # Bound replay work without rewriting every position on every tick.
                if now - trade.checked_at >= 60:
                    trade.checked_at = now
            else:
                events.append((at, trade))
        for ts, trade in sorted(events, key=lambda event: event[0]):
            if trade.status == "PENDING":
                await self._spot(wallet, trade, ts, _fill(PAIRS[trade.symbol], trade, ts))
            else:
                self._settle(wallet, trade, ts, automatic=True)
        await self.session.flush()
        return wallet, now, remaining

    async def execute(self, request_id: UUID, intent: dict) -> dict:
        wallet, now, active = await self.synchronize()
        previous = await self.session.scalar(
            select(Entry).where(Entry.user_id == self.user_id, Entry.request_id == request_id)
        )
        if previous:
            if previous.intent != intent:
                raise APIError("idempotency_conflict", "Request ID already belongs to another action", 409)
            await self.session.commit()
            return {"replayed": True, "id": str(previous.trade_id), "event": previous.kind}
        if intent["action"] != "cancel" and not 0 <= now - intent["quoted_at"] <= 16:
            raise APIError("stale_price", "Refresh the price before trading", 409)
        if intent["action"] == "place":
            entry = await self._place(wallet, intent, now, len(active))
        else:
            trade = await self.session.scalar(
                select(Trade).where(Trade.id == UUID(intent["id"]), Trade.user_id == self.user_id)
            )
            if trade is None:
                raise APIError("not_found", "Order not found", 404)
            if intent["action"] == "cancel":
                entry = await self._cancel(wallet, trade, now)
            else:
                entry = self._settle(wallet, trade, now, automatic=False)
        entry.request_id, entry.intent = request_id, intent
        await self.session.commit()
        return {"replayed": False, "id": str(entry.trade_id), "event": entry.kind}
