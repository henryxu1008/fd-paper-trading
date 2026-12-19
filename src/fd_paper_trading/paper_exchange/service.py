"""Transactional practice exchange. Each command and replay holds the owner's wallet lock."""

import heapq
from collections.abc import Callable
from decimal import Decimal
from itertools import count
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..api.errors import APIError
from ..persistence.models import User
from . import assets, inbox
from .copying import Copier
from .catalogue import FUTURES_FEE, GRANT, LEVERAGES, PAIRS, Pair
from .events import PROTECTION, check, synthetic_event
from .matching import fill_facts, settle_spot, walk
from .models import Entry, Holding, Trade, Wallet
from .rules import (
    FUNDING_INTERVAL, FUNDING_RATE, ZERO, cash, futures_payout, margin_cost, number,
    option_payout, option_terms, spot_amount, spot_cost,
)
from .tape import SYNTHETIC, Frame, Tape

ACTIVE = ("PENDING", "ACTIVE")
MAX_ACTIVE = 100


def resolve_pair(symbol: str) -> Pair:
    pair = PAIRS.get(symbol)
    if pair is None:
        raise APIError("unknown_symbol", "Unknown practice symbol", 404)
    return pair


def _price(pair: Pair, raw: str) -> Decimal:
    price = Decimal(raw)
    if price <= 0 or price % pair.price_step:
        raise APIError("invalid_limit", "Price must be a positive multiple of the instrument tick")
    return price


def _protection(trade: Trade, intent: dict, mark: Decimal) -> dict:
    long = trade.side != "SHORT"
    plan = {}
    for field in PROTECTION:
        if not intent.get(field):
            continue
        if field == "trail_pct":
            if not 0 < Decimal(intent[field]) < 100:
                raise APIError("invalid_protection", "Trailing percent must be between zero and 100")
            plan["extreme"] = number(mark)
        else:
            level = _price(PAIRS[trade.symbol], intent[field])
            above = (field == "take_profit") == long
            if level == mark or (level > mark) != above:
                raise APIError("invalid_protection", "Check the direction of your protective prices")
        plan[field] = intent[field]
    return plan


def _reserve(trade: Trade, price: Decimal, size: Decimal) -> Decimal:
    pair = PAIRS[trade.symbol]
    if trade.product == "spot":
        return spot_cost(pair, price, size, True)[0] if trade.side == "BUY" else ZERO
    value = size * price / pair.quote_per_usdt
    return cash(value / trade.leverage, debit=True) + cash(value * FUTURES_FEE, debit=True)


def _next_funding(ts: int) -> int:
    return (ts // FUNDING_INTERVAL + 1) * FUNDING_INTERVAL


class Exchange:
    def __init__(self, session: AsyncSession, user_id: UUID, clock: Callable[[], int], tape: Tape = SYNTHETIC):
        self.session = session
        self.user_id = user_id
        self.clock = clock
        self.tape = tape
        self.frames: dict[str, Frame] = {}

    def frame(self, symbol: str, now: int) -> Frame:
        if symbol not in self.frames:
            self.frames[symbol] = self.tape.frame(symbol, now)
        return self.frames[symbol]

    async def _lock(self) -> tuple[Wallet, int]:
        wallet = await self.session.get(Wallet, self.user_id, with_for_update=True, populate_existing=True)
        if wallet is None:
            # Enrollment and account management lock the user before the wallet.
            # Acquire the FK lock before competing for the new wallet's unique
            # key, or a concurrent first visit can hold that key and wait on them.
            await self.session.scalar(
                select(User.id).where(User.id == self.user_id).with_for_update(read=True, key_share=True)
            )
            await self.session.execute(
                insert(Wallet).values(user_id=self.user_id, available=ZERO, sequence=0)
                .on_conflict_do_nothing(index_elements=[Wallet.user_id])
            )
            wallet = await self.session.get(Wallet, self.user_id, with_for_update=True, populate_existing=True)
        if wallet is None:
            raise RuntimeError("Failed to initialize exchange wallet")
        now = self.clock()
        now -= now % self.tape.tick
        self.frames.clear()
        if wallet.sequence == 0:
            self._book(wallet, None, "GRANT", GRANT, now)
        return wallet, now

    def _book(self, wallet: Wallet, trade: Trade | None, kind: str, amount: Decimal, ts: int,
              *, fee: Decimal | None = None, **facts) -> Entry:
        if wallet.available + amount < 0:
            raise APIError("insufficient_usdt", "Insufficient virtual USDT")
        wallet.available += amount
        wallet.sequence += 1
        if trade:
            facts.setdefault("quantity", number(trade.quantity))
            facts.setdefault("entry_price", number(trade.entry_price))
            facts.setdefault("collateral", number(trade.collateral) if trade.product != "spot" else None)
            facts["plan"] = trade.plan
            facts["source"] = self.tape.name
        entry = Entry(
            user_id=self.user_id, sequence=wallet.sequence, trade_id=trade.id if trade else None,
            kind=kind, amount=amount, balance=wallet.available, occurred_at=ts, fee=fee, detail=facts,
        )
        self.session.add(entry)
        inbox.on_entry(self, entry, trade)
        return entry

    async def adjust_funding(self, action: str, amount: str, request_id: UUID) -> None:
        """Book an operator adjustment in the same transaction as its audit row."""
        wallet, now = await self._lock()
        operation = {"credit": "deposit", "debit": "withdraw"}[action]
        entry = await assets.move(self, wallet, {"operation": operation, "amount": amount}, now)
        entry.detail = {**entry.detail, "administrative": True, "adjustment_id": str(request_id)}

    async def _holding(self, symbol: str) -> Holding:
        holding = await self.session.get(Holding, (self.user_id, symbol))
        if holding is None:
            holding = Holding(user_id=self.user_id, symbol=symbol, quantity=ZERO, locked=ZERO,
                              cost_basis=ZERO, avg_price=ZERO, realized_pnl=ZERO)
            self.session.add(holding)
        return holding

    async def _spot(self, wallet, trade, ts, release, facts):
        pair, size = PAIRS[trade.symbol], trade.quantity
        buy = trade.side == "BUY"
        holding = await self._holding(pair.symbol)
        if not buy and holding.quantity - holding.locked < size:
            raise APIError("insufficient_position", "Insufficient unlocked quantity")
        trade.status, trade.finished_at = "FILLED", ts
        change, trade.fee, trade.realized_pnl = settle_spot(holding, pair, trade.side, facts)
        return self._book(wallet, trade, trade.side, release + change, ts, fee=trade.fee,
                          realized_pnl=number(trade.realized_pnl) if not buy else None, **facts)

    async def _hold(self, wallet, trade, ts):
        if self.active_count >= MAX_ACTIVE:
            raise APIError("too_many_active", "Cancel a pending order first", 409)
        self.active_count += 1
        trade.status = "PENDING"
        if trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            if holding.quantity - holding.locked < trade.quantity:
                raise APIError("insufficient_position", "Insufficient unlocked quantity")
            holding.locked += trade.quantity
        else:
            price = trade.limit_price or Decimal(trade.plan["stop_price"])
            trade.collateral = _reserve(trade, price, trade.quantity)
        return self._book(wallet, trade, "HOLD", -trade.collateral, ts, price=number(trade.limit_price))

    async def _cancel(self, wallet, trade, now, reason=None):
        if trade.status != "PENDING":
            raise APIError("not_pending", "This order is no longer pending", 409)
        if trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            holding.locked -= trade.quantity
        release = trade.collateral
        trade.collateral = ZERO
        trade.status, trade.finished_at = "CANCELLED", now
        self.active_count -= 1
        return self._book(wallet, trade, "CANCEL", release, now, price=number(trade.limit_price), reason=reason)

    async def _match(self, wallet, trade, frame, ts):
        """GTC limits keep their unfilled reservation. Market remainders are IOC."""
        pending = trade.status == "PENDING"
        buy = trade.side in ("BUY", "LONG")
        original = wallet.liquidity
        result = walk(wallet, frame, buy, trade.quantity, trade.limit_price)
        if not result.filled_quantity:
            if pending:
                if not trade.limit_price and not (trade.plan or {}).get("oco"):
                    return await self._cancel(wallet, trade, ts, "no_depth")
                return None
            if trade.limit_price:
                return await self._hold(wallet, trade, ts)
            raise APIError("no_depth", "No remaining quantity at the displayed prices", 409)
        filled = result.filled_quantity
        remaining = trade.quantity - filled
        keep = remaining > 0 and bool(trade.limit_price or (trade.plan or {}).get("oco"))
        release = trade.collateral if pending else ZERO
        reserve = _reserve(trade, trade.limit_price, remaining) if keep else ZERO
        cost = _reserve(trade, result.avg_fill_price, filled)
        if trade.side == "BUY":
            gross = sum(p * q for p, q in result.fills)
            cost = spot_amount(gross / PAIRS[trade.symbol].quote_per_usdt, True)[0]
        if pending and release + wallet.available < cost + reserve:
            # Stops and short limit entries can gap beyond the reservation.
            wallet.liquidity = original
            return await self._cancel(wallet, trade, ts, "insufficient_usdt")
        if pending and keep and trade.product == "futures" and self.active_count >= MAX_ACTIVE:
            wallet.liquidity = original
            return await self._cancel(wallet, trade, ts, "too_many_active")
        if pending and trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            holding.locked -= filled if keep else trade.quantity
        facts = dict(fill_facts(result), remaining=number(remaining), resting=keep, sample=frame.at)
        if keep:
            # A partial perpetual entry creates its own isolated lot. Its parent
            # keeps the original id so cancellation affects only the unfilled size.
            parent = trade
            trade = Trade(id=uuid4(), user_id=self.user_id, symbol=parent.symbol, product=parent.product,
                          side=parent.side, leverage=parent.leverage, limit_price=parent.limit_price,
                          quantity=filled, status="NEW", collateral=ZERO, fee=ZERO, created_at=ts,
                          checked_at=frame.at, plan={**(parent.plan or {}), "parent_id": str(parent.id)})
            self.session.add(trade)
            parent.quantity = remaining
            facts["parent_id"] = str(parent.id)
            if pending:
                parent.collateral = reserve
                release -= reserve
            else:
                await self._hold(wallet, parent, ts)
            await self.session.flush()
        elif pending:
            self.active_count -= 1
        trade.entry_price, trade.quantity, trade.collateral = result.avg_fill_price, filled, ZERO
        if trade.product == "spot":
            return await self._spot(wallet, trade, ts, release, facts)
        if self.active_count >= MAX_ACTIVE:
            raise APIError("too_many_active", "Close or cancel a position first", 409)
        self.active_count += 1
        trade.status = "ACTIVE"
        trade.plan = {**(trade.plan or {}), "next_funding": _next_funding(ts), "funding": "0"}
        if trade.plan.get("trail_pct"):
            trade.plan["extreme"] = number(frame.mark)
        trade.collateral, trade.fee = margin_cost(trade)
        if keep:
            self.children.append(trade)
        opened = self._book(wallet, trade, "OPEN", release - trade.collateral - trade.fee, ts, fee=trade.fee, **facts)
        # A resting order can gap through its protective level on the fill itself.
        reason = check(trade, frame)
        if reason:
            self._close(wallet, trade, frame, ts, reason)
        elif not pending:
            inbox.warn(self, trade, ts, frame)
        return opened

    async def _place(self, wallet, intent, now):
        pair = resolve_pair(intent["symbol"])
        qty, side, product = Decimal(intent["quantity"]), intent["side"], intent["product"]
        if qty <= 0:
            raise APIError("invalid_quantity", "Enter a positive quantity")
        frame = self.frame(pair.symbol, now).require()
        if not pair.is_open(now) and side != "SELL":
            raise APIError("market_closed", "Only sales and position closures during a break", 409)
        trade = Trade(
            id=uuid4(), user_id=self.user_id, symbol=pair.symbol, product=product, side=side,
            quantity=qty, status="NEW", collateral=ZERO, fee=ZERO, created_at=now, checked_at=frame.at, plan={},
        )
        if intent.get("limit_price") is not None:
            trade.limit_price = _price(pair, intent["limit_price"])
        buy = side in ("BUY", "LONG")
        basis = frame.quote.ask if buy else frame.quote.bid
        if trade.limit_price:
            basis = (min if buy else max)(trade.limit_price, basis)
        if intent.get("stop_price"):
            stop = _price(pair, intent["stop_price"])
            if (stop <= frame.quote.ask if buy else stop >= frame.quote.bid):
                raise APIError("invalid_trigger", "Buy stops must exceed ask and sell stops must be below bid")
            trade.plan["stop_price"] = number(stop)
            basis = trade.limit_price or stop
        if product == "futures":
            if intent["leverage"] not in LEVERAGES:
                raise APIError("invalid_leverage", "Unsupported practice leverage")
            trade.leverage = intent["leverage"]
            trade.plan.update(_protection(trade, intent, basis))
        if product == "spot" and any(intent.get(k) for k in PROTECTION):
            if side != "SELL" or trade.limit_price or trade.plan.get("stop_price"):
                raise APIError("invalid_protection", "Use a separate protective sell for held inventory")
            trade.plan.update(_protection(trade, intent, frame.mark), oco=True)
        if product == "options":
            basis = frame.mark
        if side != "SELL" and basis * qty / pair.quote_per_usdt < 1:
            raise APIError("minimum_order", "Minimum notional is 1 virtual USDT")
        self.session.add(trade)
        if product == "options":
            if self.active_count >= MAX_ACTIVE:
                raise APIError("too_many_active", "Close or cancel a position first", 409)
            duration = intent["duration"]
            trade.expires_at = now + duration
            if not pair.is_open(trade.expires_at):
                raise APIError("expiry_closed", "Expiry falls outside the practice session", 409)
            trade.status, trade.entry_price = "ACTIVE", basis
            trade.strike, trade.collateral = option_terms(pair, basis, qty, side, duration, intent["offset_ticks"])
            await self.session.flush()
            return self._book(wallet, trade, "PREMIUM", -trade.collateral, now, fee=ZERO, price=number(basis))
        await self.session.flush()
        if trade.plan.get("stop_price") or trade.plan.get("oco"):
            return await self._hold(wallet, trade, now)
        return await self._match(wallet, trade, frame, now)

    def _close(self, wallet, trade, frame, ts, reason, size=None):
        automatic = reason != "CLOSED"
        if trade.product != "futures" or trade.status != "ACTIVE":
            raise APIError("not_active", "No active perpetual position", 409)
        if size is None:
            size = trade.quantity
        if not ZERO < size <= trade.quantity:
            raise APIError("invalid_quantity", "Close size must not exceed the open position")
        plan = trade.plan or {}
        if automatic:
            trade.plan = plan = {**plan, "exit": reason}
        result = walk(wallet, frame, trade.side == "SHORT", size)
        if not result.filled_quantity:
            if automatic:
                return None
            raise APIError("no_depth", "No executable depth", 409)
        closed, price = result.filled_quantity, result.avg_fill_price
        rest = trade.quantity - closed

        def share(total):
            return cash(total * closed / trade.quantity) if rest else total

        margin, open_fee = share(trade.collateral), share(trade.fee)
        funding = Decimal(plan.get("funding", "0"))
        allocated = share(funding)
        payout, fee = futures_payout(trade, price, closed, margin)
        realized = payout - margin - open_fee + allocated
        trade.realized_pnl = (trade.realized_pnl or ZERO) + realized
        trade.exit_price = price
        if rest:
            trade.quantity = rest
            trade.collateral -= margin
            trade.fee -= open_fee
            trade.plan = {**plan, "funding": number(funding - allocated)}
        else:
            trade.finished_at = ts
            trade.status = "LIQUIDATED" if reason == "LIQUIDATED" else "CLOSED"
            self.active_count -= 1
        kind = reason if not rest else "PARTIAL_CLOSE"
        return self._book(wallet, trade, kind, payout, ts, fee=fee, **fill_facts(result),
                          realized_pnl=number(realized), funding=number(allocated), collateral=number(margin),
                          reason=reason, remaining=number(rest), sample=frame.at)

    def _fund(self, wallet, trade, frame):
        value = frame.mark * trade.quantity / PAIRS[trade.symbol].quote_per_usdt
        rate = -FUNDING_RATE if trade.side == "LONG" else FUNDING_RATE
        delta = max(-trade.collateral, cash(value * rate))
        trade.collateral += delta
        trade.plan = {**trade.plan, "adjusted": True, "next_funding": _next_funding(frame.at),
                      "funding": number(Decimal(trade.plan.get("funding", "0")) + delta)}
        self._book(wallet, trade, "FUNDING", ZERO, frame.at, price=number(frame.mark), funding=number(delta))

    async def _event(self, wallet, trade, frame, reason):
        ts = frame.at
        if reason == "EXPIRED":
            trade.exit_price = frame.mark
            payout = option_payout(trade, frame.mark)
            trade.status, trade.finished_at = "EXPIRED", ts
            trade.realized_pnl = payout - trade.collateral
            self.active_count -= 1
            self._book(wallet, trade, "EXPIRED", payout, ts, fee=ZERO,
                       price=number(frame.mark), realized_pnl=number(trade.realized_pnl))
        elif trade.status == "PENDING":
            if reason == "TRIGGER":
                trade.plan = {**trade.plan, "triggered_at": ts}
            elif (trade.plan or {}).get("oco"):
                trade.plan = {**trade.plan, "exit": reason}
            await self._match(wallet, trade, frame, ts)
        else:
            if reason == "FUNDING":
                self._fund(wallet, trade, frame)
                reason = check(trade, frame)
                if not reason:
                    return
            self._close(wallet, trade, frame, ts, reason)

    async def synchronize(self) -> tuple[Wallet, int, list[Trade]]:
        """Replay the earliest event across orders before making the next decision."""
        wallet, now = await self._lock()
        trades = list(await self.session.scalars(
            select(Trade).where(Trade.user_id == self.user_id, Trade.status.in_(ACTIVE))
            .order_by(Trade.created_at, Trade.id)
        ))
        self.active_count = len(trades)
        self.children = []
        queue = []
        serial = count()
        windows = {}
        if self.tape is not SYNTHETIC:
            for symbol in {t.symbol for t in trades}:
                first = min(t.checked_at for t in trades if t.symbol == symbol)
                last = self.frame(symbol, now)
                windows[symbol] = await self.tape.replay(self.session, symbol, first, last.at) if first < last.at else []

        def schedule(t):
            if t.status not in ACTIVE:
                return
            if self.tape is SYNTHETIC:
                event = synthetic_event(t, now)
                if event:
                    ts, reason = event
                    heapq.heappush(queue, (ts, next(serial), t, self.tape.frame(t.symbol, ts), reason))
                elif now - t.checked_at >= 60 or (t.plan or {}).get("trail_pct"):
                    t.checked_at = now
            else:
                for frame in windows[t.symbol]:
                    if frame.at > t.checked_at:
                        reason = check(t, frame)
                        if reason:
                            heapq.heappush(queue, (frame.at, next(serial), t, frame, reason))
                            return
                t.checked_at = self.frames[t.symbol].at

        for trade in trades:
            schedule(trade)
        while queue:
            ts, _, trade, frame, reason = heapq.heappop(queue)
            trade.checked_at = ts
            await self._event(wallet, trade, frame, reason)
            schedule(trade)
            for child in self.children:
                trades.append(child)
                schedule(child)
            self.children.clear()
        current = [t for t in trades if t.status in ACTIVE]
        for trade in current:
            if trade.status == "ACTIVE":
                inbox.warn(self, trade, now, self.frame(trade.symbol, now))
        await self.session.flush()
        return wallet, now, current

    async def _manage(self, wallet, intent, now):
        trade = await self.session.scalar(
            select(Trade).where(Trade.id == UUID(intent["id"]), Trade.user_id == self.user_id)
        )
        if trade is None:
            raise APIError("not_found", "Order not found", 404)
        action = intent["action"]
        if action == "cancel":
            return await self._cancel(wallet, trade, now)
        if trade.product != "futures" or trade.status != "ACTIVE":
            raise APIError("not_active", "No active perpetual position", 409)
        frame = self.frame(trade.symbol, now).require()
        if action == "close":
            size = Decimal(intent["quantity"]) if intent.get("quantity") else trade.quantity
            return self._close(wallet, trade, frame, now, "CLOSED", size)
        plan = trade.plan or {}
        if plan.get("exit"):
            raise APIError("not_active", "An automatic close is already in progress", 409)
        if action == "margin":
            delta = Decimal(intent["amount"])
            if delta <= 0:
                raise APIError("invalid_quantity", "Enter a positive margin increase")
            trade.collateral += delta
            trade.plan = {**plan, "adjusted": True}
            return self._book(wallet, trade, "MARGIN", -delta, now, price=number(frame.mark))
        if action == "protect":
            risk = _protection(trade, intent, frame.mark)
            trade.plan = {k: v for k, v in plan.items() if k not in (*PROTECTION, "extreme")} | risk
            trade.checked_at = frame.at
            return self._book(wallet, trade, "PROTECT", ZERO, now, price=number(frame.mark))
        raise APIError("invalid_action", "Unknown command")

    async def execute(self, request_id: UUID, intent: dict) -> dict:
        wallet, now, _ = await self.synchronize()
        previous = await self.session.scalar(
            select(Entry).where(Entry.user_id == self.user_id, Entry.request_id == request_id)
        )
        if previous:
            if previous.intent != intent:
                raise APIError("idempotency_conflict", "Request ID already belongs to another action", 409)
            entry = previous
        else:
            if "quoted_at" in intent and not 0 <= now - intent["quoted_at"] <= 16:
                raise APIError("stale_price", "Refresh the price before trading", 409)
            if intent["action"] == "place":
                entry = await self._place(wallet, intent, now)
            elif intent["action"] in ("copy_start", "strategy_start", "trader_copy"):
                entry = await Copier(self, wallet, now).start(intent)
            elif intent["action"] == "copy_control":
                entry = await Copier(self, wallet, now).control(intent)
            elif intent["action"] == "reward":
                from .community import claim

                entry = await claim(self, wallet, intent["reward"], now)
            elif intent["action"] == "asset":
                entry = await assets.move(self, wallet, intent, now)
            else:
                entry = await self._manage(wallet, intent, now)
            entry.request_id, entry.intent = request_id, intent
        await self.session.commit()
        reference = entry.trade_id or (entry.detail or {}).get("copy_id") or entry.request_id
        return {"replayed": bool(previous), "id": str(reference), "event": entry.kind,
                "execution": entry.detail}
