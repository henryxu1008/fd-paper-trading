"""Transactional practice exchange. Each command and replay holds the owner's wallet lock."""

import heapq
from collections.abc import Callable
from contextlib import AbstractContextManager, aclosing, asynccontextmanager, nullcontext
from decimal import Decimal
from enum import IntEnum
from itertools import count
from typing import NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import bindparam, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from ..persistence.models import User
from . import advanced, assets, command_receipts, command_state, inbox, order_book, risk, timed_options
from .copying import Copier, Opening
from .cross_replay import CrossReplay
from .catalogue import GRANT, LEVERAGES, PAIRS, Pair
from .events import PROTECTION, check, synthetic_event
from .matching import arrival, fill_facts, quote_depth, settle_spot, walk
from .models import Entry, Holding, Trade, TrialChallenge, Wallet
from .order_posting import post_single_spot
from .replay_window import windows
from .rules import (
    ACTIVE, funding_change, next_funding, ZERO, cash, close_amounts, is_cross, margin_cost, number,
    option_payout, option_terms, order_reserve, spot_amount,
)
from .settlement_due import CHECKPOINT_SECONDS
from .sessions import public_session
from .tape import SYNTHETIC, TRIAL_QUOTES, Frame, Tape, session_open, source_for

MAX_ACTIVE = 100
_LOCK = (select(Wallet).where(Wallet.user_id == bindparam("owner")).with_for_update()
         .execution_options(populate_existing=True))
_ACTIVE_OWNER = select(User.is_active).where(User.id == bindparam("owner"))
_TRIAL_GRANT = (select(TrialChallenge.initial_usdt)
                .join(User, User.id == TrialChallenge.user_id)
                .where(User.id == bindparam("owner"), User.is_active, TrialChallenge.admission(),
                       TrialChallenge.revoked_at.is_(None),
                       TrialChallenge.retired_at.is_(None))
                .with_for_update(of=User, read=True, key_share=True))


class ReplayPhase(IntEnum):
    POOL_FUNDING = 0
    ORDER = 1


class ReplayEvent(NamedTuple):
    at: int
    phase: ReplayPhase
    priority: tuple
    trade: Trade
    frame: Frame
    reason: str


class CommandDecision(NamedTuple):
    at: int
    target: Trade | None
    placement: dict
    opening: Opening | None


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


def _require_pending(trade: Trade) -> None:
    if trade.status != "PENDING":
        raise APIError("not_pending", "This order is no longer pending", 409)


@asynccontextmanager
async def _after_settlement(session: AsyncSession):
    """Keep replayed ledger effects if a subsequent command fails partway through."""
    try:
        async with session.begin_nested():
            yield
    except APIError:
        # The savepoint has already rolled back the command, including any
        # flushed cancellation leg. Only the outer replay can now commit.
        await session.commit()
        raise


class Exchange:
    def __init__(self, session: AsyncSession, user_id: UUID, clock: Callable[[], int], tape: Tape = SYNTHETIC,
                 *, phase: Callable[[str], AbstractContextManager] = nullcontext, locked: Wallet | None = None):
        self.phase = phase
        self._admitted = (session.get_transaction(), locked) if locked is not None else None
        self._inventory: dict[str, Holding | None] = {}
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
        wallet = None
        if self._admitted is not None:
            transaction, row = self._admitted
            self._admitted = None
            if (transaction is not None and transaction is self.session.get_transaction()
                    and row in self.session and row.user_id == self.user_id):
                wallet = row
        if wallet is None:
            wallet = await self.session.scalar(_LOCK, {"owner": self.user_id})
        if wallet is None:
            # Enrollment and account management lock the user before the wallet.
            # Acquire the FK lock before competing for the new wallet's unique
            # key, or a concurrent first visit can hold that key and wait on them.
            if self.session.info.get("trial"):
                # The admission receipt is bound to this user ID, never to
                # a recycled address. Snapshot its grant under the same FK lock.
                result = await self.session.execute(_TRIAL_GRANT, {"owner": self.user_id})
                initial = result.scalar_one_or_none()
                if initial is None:
                    raise APIError("invalid_credentials", "Account unavailable", 401)
            else:
                await self.session.scalar(
                    select(User.id).where(User.id == self.user_id).with_for_update(read=True, key_share=True)
                )
                initial = int(GRANT)
            wallet = await self.session.scalar(
                insert(Wallet).values(user_id=self.user_id, available=ZERO, sequence=0, initial_usdt=initial)
                .on_conflict_do_nothing(index_elements=[Wallet.user_id]).returning(Wallet)
            )
            # Only a competing insert can leave us without the newly owned row.
            # Re-read the winner in a new statement and lock its latest state.
            if wallet is None:
                wallet = await self.session.scalar(_LOCK, {"owner": self.user_id})
        if wallet is None:
            raise RuntimeError("Failed to initialize exchange wallet")
        # Trial closure locks the user, then the wallet. A command authorized
        # before that transaction committed must check again in a new snapshot
        # after obtaining the wallet (or the FK lock on first enrollment).
        # Never request a user lock in the reverse order.
        if self.session.info.get("trial") and not await self.session.scalar(_ACTIVE_OWNER, {"owner": self.user_id}):
            raise APIError("invalid_credentials", "Account unavailable", 401)
        now = self.clock()
        now -= now % self.tape.tick
        self.frames.clear()
        self._inventory.clear()
        if wallet.sequence == 0:
            self._book(wallet, None, "GRANT", Decimal(wallet.initial_usdt), now)
        return wallet, now

    def _book(self, wallet: Wallet, trade: Trade | None, kind: str, amount: Decimal, ts: int,
              *, fee: Decimal | None = None, **facts) -> Entry:
        if wallet.available + amount < 0:
            raise APIError("insufficient_usdt", "Insufficient virtual USDT")
        wallet.available += amount
        wallet.sequence += 1
        # A delayed replay can execute on yesterday's quote but enter today's journal.
        facts["booked_at"] = self.clock()
        if trade:
            facts.update(symbol=trade.symbol, product=trade.product, side=trade.side)
            facts.setdefault("quantity", number(trade.quantity))
            facts.setdefault("entry_price", number(trade.entry_price))
            facts.setdefault("collateral", number(trade.collateral) if trade.product != "spot" else None)
            facts["plan"] = trade.plan
            facts["source"] = source_for(self.tape, trade.symbol)
        entry = Entry(
            user_id=self.user_id, sequence=wallet.sequence, trade_id=trade.id if trade else None, trade=trade,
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
        # Keep even a missing row for this command. A SELECT after a fill
        # would autoflush intermediate order and wallet states.
        if symbol not in self._inventory:
            self._inventory[symbol] = await self.session.get(Holding, (self.user_id, symbol))
        holding = self._inventory[symbol]
        if holding is None:
            holding = Holding(user_id=self.user_id, symbol=symbol, quantity=ZERO, locked=ZERO,
                              cost_basis=ZERO, avg_price=ZERO, realized_pnl=ZERO)
            self.session.add(holding)
            self._inventory[symbol] = holding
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

    async def _hold(self, wallet, trade, ts, frame):
        if self.active_count >= MAX_ACTIVE:
            raise APIError("too_many_active", "Cancel a pending order first", 409)
        self.active_count += 1
        trade.status = "PENDING"
        # Wallet sequences are monotone even when both orders share a tick.
        trade.plan = {**(trade.plan or {}), "queued_at_sequence": wallet.sequence + 1}
        if trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            if holding.quantity - holding.locked < trade.quantity:
                raise APIError("insufficient_position", "Insufficient unlocked quantity")
            holding.locked += trade.quantity
        else:
            price = trade.limit_price or Decimal(trade.plan["stop_price"])
            if trade.plan.get("oco") and trade.side == "BUY":
                price = max(price, Decimal(trade.plan["stop_price"]))
            trade.collateral = order_reserve(trade, price, trade.quantity)
        return self._book(wallet, trade, "HOLD", -trade.collateral, ts, price=number(trade.limit_price),
                          reserved=number(trade.collateral), **arrival(frame, trade.side))

    async def _cancel(self, wallet, trade, now, reason=None):
        _require_pending(trade)
        if trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            holding.locked -= trade.quantity
        release = trade.collateral
        trade.collateral = ZERO
        trade.status, trade.finished_at = "CANCELLED", now
        self.active_count -= 1
        return self._book(wallet, trade, "CANCEL", release, now, price=number(trade.limit_price),
                          released=number(release), reason=reason)

    async def _match(self, wallet, trade, frame, ts):
        """GTC limits keep their unfilled reservation. Market remainders are IOC."""
        pending = trade.status == "PENDING"
        buy = trade.side in ("BUY", "LONG")
        if pending:
            advanced.release(trade, ts)
            advanced.consume_queue(wallet, trade, self.trades, frame)
        plan = trade.plan or {}
        # Keep the submitted limit on the immutable order record. A triggered
        # stop uses an IOC market execution, never that limit.
        limit = None if plan.get("oco_leg") == "stop" else trade.limit_price
        size = order_book.visible(trade)
        result, liquidity = quote_depth(wallet, frame, buy, size, limit)
        tif = plan.get("time_in_force")
        if tif == "FOK" and result.filled_quantity != trade.quantity:
            raise APIError("fok_unfilled", "Not enough eligible depth for the entire order", 409)
        if not result.filled_quantity:
            if pending:
                if not limit and (not plan.get("oco") or plan.get("oco_leg")):
                    return await self._cancel(wallet, trade, ts, "no_depth")
                return None
            if trade.limit_price and tif != "IOC":
                return await self._hold(wallet, trade, ts, frame)
            raise APIError("no_depth", "No remaining quantity at the displayed prices", 409)
        filled = result.filled_quantity
        remaining = trade.quantity - filled
        protective = plan.get("oco") and not plan.get("oco_limit")
        keep = remaining > 0 and bool(limit or protective) and tif != "IOC"
        release = trade.collateral if pending else ZERO
        reserve = order_reserve(trade, trade.limit_price, remaining) if keep else ZERO
        cost = order_reserve(trade, result.avg_fill_price, filled)
        if trade.side == "BUY":
            gross = sum(p * q for p, q in result.fills)
            cost = spot_amount(gross / PAIRS[trade.symbol].quote_per_usdt, True)[0]
        if pending and release + wallet.available < cost + reserve:
            # Stops and short limit entries can gap beyond the reservation.
            return await self._cancel(wallet, trade, ts, "insufficient_usdt")
        if pending and cost + reserve > release and self.monitor:
            # A stop can gap through its reservation while other cross positions
            # need cash. Do not use the additional cash pledged to those lots.
            if cost + reserve - release > self.monitor.spendable(wallet.available, self.trades, ts):
                return await self._cancel(wallet, trade, ts, "cross_margin")
        if trade.product == "futures":
            gross = result.avg_fill_price * filled + (trade.limit_price * remaining if keep else ZERO)
            try:
                risk.admit(self.trades, trade, gross / PAIRS[trade.symbol].quote_per_usdt)
            except APIError as error:
                if not pending:
                    raise
                return await self._cancel(wallet, trade, ts, error.code)
        if pending and keep and trade.product == "futures" and self.active_count >= MAX_ACTIVE:
            return await self._cancel(wallet, trade, ts, "too_many_active")
        wallet.liquidity = liquidity
        advanced.after_fill(trade, filled, remaining, ts, wallet.sequence + 1)
        if pending and trade.side == "SELL":
            holding = await self._holding(trade.symbol)
            holding.locked -= filled if keep else trade.quantity
        if plan.get("oco_limit") and not plan.get("oco_leg"):
            # A quote touching the limit is insufficient. An earlier order may
            # have exhausted this frame's depth, leaving the stop in force.
            trade.plan = {**plan, "oco_leg": "limit", "triggered_at": ts}
        facts = dict(fill_facts(result), remaining=number(remaining), resting=keep,
                     reserved=number(reserve), sample=frame.at)
        if not pending and not keep:
            facts.update(arrival(frame, trade.side))
        if keep:
            # A partial perpetual entry creates its own lot. Its parent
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
                await self._hold(wallet, parent, ts, frame)
        elif pending:
            self.active_count -= 1
        trade.entry_price, trade.quantity, trade.collateral = result.avg_fill_price, filled, ZERO
        if trade.product == "spot":
            return await self._spot(wallet, trade, ts, release, facts)
        if self.active_count >= MAX_ACTIVE:
            raise APIError("too_many_active", "Close or cancel a position first", 409)
        self.active_count += 1
        trade.status = "ACTIVE"
        trade.plan = {**(trade.plan or {}), "next_funding": next_funding(ts), "funding": "0"}
        if is_cross(trade):
            trade.plan["risk_mark"] = number(frame.mark)
            if self.monitor:
                self.monitor.observe(frame)
        if trade.plan.get("trail_pct"):
            trade.plan["extreme"] = number(frame.mark)
        trade.collateral, trade.fee = margin_cost(trade)
        if keep:
            self.children.append(trade)
        if not pending:
            self.trades.append(trade)
        opened = self._book(wallet, trade, "OPEN", release - trade.collateral - trade.fee, ts, fee=trade.fee, **facts)
        # A resting order can gap through its protective level on the fill itself.
        reason = check(trade, frame)
        if reason:
            self._close(wallet, trade, frame, ts, reason)
        elif not pending and not is_cross(trade):
            # Cross warnings use the post-command admission snapshot below.
            self._warn(trade, ts, {})
        return opened

    async def _place(self, wallet, intent, now):
        pair = resolve_pair(intent["symbol"])
        if intent["product"] == "options":
            trial = self.session.info.get("trial", False)
            if trial and "stake_usdt" in intent:
                return await self._place_timed_option(wallet, intent, pair, now)
            if trial or "stake_usdt" in intent:
                raise APIError("option_terms_changed", "Use the option ticket supported by this venue", 409)
        qty, side, product = Decimal(intent["quantity"]), intent["side"], intent["product"]
        if qty <= 0:
            raise APIError("invalid_quantity", "Enter a positive quantity")
        frame = self.frame(pair.symbol, now).require(now)
        if not session_open(self.tape, pair, now) and side != "SELL":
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
        if intent.get("oco"):
            # One reservation for two mutually exclusive legs. Require both
            # sides to rest so the order cannot immediately cross either way.
            if (not trade.limit_price or not trade.plan.get("stop_price")
                    or any(intent.get(k) for k in PROTECTION)
                    or (trade.limit_price >= frame.quote.ask if buy else trade.limit_price <= frame.quote.bid)):
                raise APIError("invalid_oco", "Use a resting limit and an opposite stop")
            trade.plan.update(oco=True, oco_limit=number(trade.limit_price))
        if product == "futures":
            if intent["leverage"] not in LEVERAGES:
                raise APIError("invalid_leverage", "Unsupported practice leverage")
            trade.leverage = intent["leverage"]
            trade.plan.update(margin_mode=intent.get("margin_mode", "isolated"),
                              position_mode=intent.get("position_mode", "hedge"))
            risk.admit(self.trades, trade, (trade.limit_price or basis) * qty / pair.quote_per_usdt)
            trade.plan.update(_protection(trade, intent, basis))
        if product == "spot" and any(intent.get(k) for k in PROTECTION):
            if side != "SELL" or trade.limit_price or trade.plan.get("stop_price"):
                raise APIError("invalid_protection", "Use a separate protective sell for held inventory")
            trade.plan.update(_protection(trade, intent, frame.mark), oco=True)
        if product == "options":
            basis = frame.mark
        if product == "spot":
            advanced.configure(trade, intent, frame, wallet, self.trades, basis)
        if side != "SELL" and basis * qty / pair.quote_per_usdt < 1:
            raise APIError("minimum_order", "Minimum notional is 1 virtual USDT")
        self.session.add(trade)
        if product == "options":
            if self.active_count >= MAX_ACTIVE:
                raise APIError("too_many_active", "Close or cancel a position first", 409)
            duration = intent["duration"]
            trade.expires_at = now + duration
            if not session_open(self.tape, pair, trade.expires_at):
                raise APIError("expiry_closed", "Expiry falls outside the practice session", 409)
            trade.status, trade.entry_price = "ACTIVE", basis
            trade.strike, trade.collateral = option_terms(pair, basis, qty, side, duration, intent["offset_ticks"])
            # Recheck the actual settlement unit and rounding at execution.
            if intent.get("max_premium") is not None and trade.collateral > Decimal(intent["max_premium"]):
                raise APIError("premium_budget", "Premium exceeds your budget. Review the new quote.", 409)
            return self._book(wallet, trade, "PREMIUM", -trade.collateral, now, fee=ZERO, price=number(basis))
        if trade.plan.get("stop_price") or trade.plan.get("oco"):
            return await self._hold(wallet, trade, now, frame)
        return await self._match(wallet, trade, frame, now)

    async def _place_timed_option(self, wallet, intent, pair, now):
        expires = now + intent["duration"]
        if self.active_count >= MAX_ACTIVE:
            raise APIError("too_many_active", "Close or cancel a position first", 409)
        close = public_session(pair.symbol, now)["close"] if self.tape.name == TRIAL_QUOTES else None
        if (close is not None and expires >= close
                or not session_open(self.tape, pair, now) or not session_open(self.tape, pair, expires)):
            raise APIError("expiry_closed", "Expiry must fall within the current trading session", 409)
        stake = Decimal(intent["stake_usdt"])
        if stake < 1:
            raise APIError("minimum_order", "The minimum order amount is 1 USDT")
        rate = await timed_options.lock_return(self.session, intent["duration"], intent["return_bps"])
        self._decision_tick(intent["quoted_at"], now, allow_refresh=False)
        frame = self.frame(pair.symbol, now).require(now)
        trade = Trade(id=uuid4(), user_id=self.user_id, symbol=pair.symbol, product="options", side=intent["side"],
                      quantity=Decimal(1), status="ACTIVE", collateral=stake, fee=ZERO, created_at=now,
                      checked_at=frame.at, expires_at=expires, entry_price=frame.mark, strike=frame.mark,
                      plan={timed_options.RETURN_KEY: rate})
        self.session.add(trade)
        return self._book(wallet, trade, "PREMIUM", -stake, now, fee=ZERO, price=number(frame.mark))

    def _close(self, wallet, trade, frame, ts, reason, size=None):
        automatic = reason != "CLOSED"
        if trade.product != "futures" or trade.status != "ACTIVE":
            raise APIError("not_active", "No active perpetual position", 409)
        if size is None:
            size = trade.quantity
        if not ZERO < size <= trade.quantity:
            raise APIError("invalid_quantity", "Close size must not exceed the open position")
        plan = trade.plan or {}
        starting_liquidation = reason == "LIQUIDATED" and plan.get("exit") != reason
        if automatic:
            trade.plan = plan = {**plan, "exit": reason}
        result = walk(wallet, frame, trade.side == "SHORT", size)
        if not result.filled_quantity:
            if starting_liquidation:
                inbox.liquidation_waiting(self, trade, ts)
            if automatic:
                return None
            raise APIError("no_depth", "No executable depth", 409)
        closed, price = result.filled_quantity, result.avg_fill_price
        rest = trade.quantity - closed

        funding = Decimal(plan.get("funding", "0"))
        margin, open_fee, allocated, payout, fee, realized = close_amounts(
            trade, price, closed, quantity=trade.quantity, collateral=trade.collateral,
            opening_fee=trade.fee, funding=funding,
        )
        if is_cross(trade):
            payout, relief = risk.settle(wallet, trade, self.trades, payout, rest)
            plan = trade.plan
            # A final gap loss may exhaust the pool before the closing fee.
            # A fee we could not collect must not earn a referral rebate.
            fee = max(ZERO, fee - relief)
            realized += relief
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
        rate = risk.funding_rate(frame.book)
        delta = funding_change(trade, frame.mark, rate)
        if trade.collateral + delta < 0:
            offset = Decimal(trade.plan.get("cross_offset", "0")) - trade.collateral - delta
            trade.plan = {**trade.plan, "cross_offset": number(offset)}
        trade.collateral = max(ZERO, trade.collateral + delta)
        trade.plan = {**trade.plan, "adjusted": True, "next_funding": next_funding(frame.at),
                      "funding": number(Decimal(trade.plan.get("funding", "0")) + delta)}
        self._book(wallet, trade, "FUNDING", ZERO, frame.at, price=number(frame.mark), funding=number(delta),
                   funding_rate=number(rate))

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
            if reason == "OCO_STOP":
                trade.plan = {**trade.plan, "oco_leg": "stop", "triggered_at": ts}
            elif reason == "TRIGGER":
                trade.plan = {**trade.plan, "triggered_at": ts}
            elif (trade.plan or {}).get("oco") and not trade.plan.get("oco_limit"):
                trade.plan = {**trade.plan, "exit": reason}
            await self._match(wallet, trade, frame, ts)
        else:
            if reason == "FUNDING":
                self._fund(wallet, trade, frame)
                reason = check(trade, frame)
                if not reason:
                    return
            self._close(wallet, trade, frame, ts, reason)

    def _warn(self, trade, now, edges):
        edge = edges.get(trade.symbol) if is_cross(trade) else None
        inbox.warn(self, trade, now, self.frame(trade.symbol, now), edge=edge)

    async def _liquidate_pool(self, wallet, ts, frames):
        # Freeze all cross exits at the same instant. Only consume depth from
        # the trigger tick. Missing depth is retried at the next actual quote.
        lots = risk.cross_lots(self.trades)
        for t in lots:
            t.checked_at = ts
            if t.symbol in frames:
                self._close(wallet, t, frames[t.symbol], ts, "LIQUIDATED")
            elif t.plan.get("exit") != "LIQUIDATED":
                t.plan = {**t.plan, "exit": "LIQUIDATED"}
                inbox.liquidation_waiting(self, t, ts)
        for t in self.trades:
            if t.status == "PENDING" and is_cross(t):
                await self._cancel(wallet, t, ts, "cross_margin")
        return lots

    async def synchronize(self) -> tuple[Wallet, int, list[Trade]]:
        """Replay the earliest event across orders before making the next decision."""
        wallet, now = await self._lock()
        trades = list(await self.session.scalars(
            select(Trade).where(Trade.user_id == self.user_id, Trade.status.in_(ACTIVE))
            .order_by(Trade.created_at, Trade.id)
        ))
        current, _ = await self._settle(wallet, now, trades)
        return wallet, now, current

    async def _settle(self, wallet: Wallet, now: int, trades: list[Trade]) -> tuple[list[Trade], risk.Pool | None]:
        self.active_count = len(trades)
        self.trades = trades
        self.children = []
        if self.tape is not SYNTHETIC:
            for symbol in {t.symbol for t in trades}:
                self.frame(symbol, now)
        self.monitor = CrossReplay(self.tape, trades) if any(map(is_cross, trades)) else None
        if not trades:
            # A newly enrolled wallet may still have its grant to flush.
            if self.session.new or self.session.dirty or self.session.deleted:
                await self.session.flush()
            return [], None
        async with aclosing(windows(self.tape, self.session, trades, self.frames, now)) as pages:
            async for until, window in pages:
                await self._replay(wallet, trades, until, window)
                if not self.active_count:
                    break
        current = [t for t in trades if t.status in ACTIVE]
        if self.monitor:
            self.monitor.remember(current)
        guard = risk.cross_pool(self, wallet, current, now) if self.monitor else None
        edges = guard.edges if guard else {}
        for trade in current:
            if trade.status == "ACTIVE":
                self._warn(trade, now, edges)
        await self.session.flush()
        return current, guard

    async def _replay(self, wallet, trades, now, window):
        queue = []
        serial = count()
        if self.monitor:
            self.monitor.load(window.frames)

        def schedule(t):
            if t.status not in ACTIVE:
                return
            if self.tape is SYNTHETIC:
                event = synthetic_event(t, now)
                if event:
                    ts, reason = event
                    enqueue(t, self.tape.frame(t.symbol, ts), reason)
                elif is_cross(t) or now - t.checked_at >= CHECKPOINT_SECONDS or (t.plan or {}).get("trail_pct"):
                    t.checked_at = now
            else:
                for frame in window.after(t):
                    reason = check(t, frame)
                    if reason:
                        enqueue(t, frame, reason)
                        return
                t.checked_at = max(t.checked_at, min(now, self.frames[t.symbol].at))

        def enqueue(t, frame, reason):
            # advance() checks the pre-settlement pool first. Keep all due
            # cross funding contiguous, ahead of same-tick fills and stops.
            phase = ReplayPhase.POOL_FUNDING if reason == "FUNDING" and is_cross(t) else ReplayPhase.ORDER
            priority = (*order_book.priority(t, frame.at, reason), next(serial))
            heapq.heappush(queue, ReplayEvent(frame.at, phase, priority, t, frame, reason))

        def fund_pool(ts):
            # No intermediate solvency checks. Keep each lot's journal entry
            # and requeue protections behind the post-settlement risk check.
            while queue and queue[0].at == ts and queue[0].phase == ReplayPhase.POOL_FUNDING:
                event = heapq.heappop(queue)
                lot, sample = event.trade, event.frame
                lot.checked_at = ts
                self._fund(wallet, lot, sample)
                followup = check(lot, sample)
                if followup:
                    enqueue(lot, sample, followup)
                else:
                    schedule(lot)

        for trade in trades:
            schedule(trade)
        while True:
            if self.monitor:
                breach = self.monitor.advance(wallet.available, trades, queue[0].at if queue else now)
                if breach is not None:
                    lots = await self._liquidate_pool(wallet, *breach)
                    queue = [event for event in queue if not is_cross(event.trade)]
                    heapq.heapify(queue)
                    for t in lots:
                        schedule(t)
                    continue
            if not queue:
                break
            if queue[0].phase == ReplayPhase.POOL_FUNDING:
                fund_pool(queue[0].at)
                continue
            event = heapq.heappop(queue)
            event.trade.checked_at = event.at
            await self._event(wallet, event.trade, event.frame, event.reason)
            schedule(event.trade)
            for child in self.children:
                trades.append(child)
                schedule(child)
            self.children.clear()

    async def _management_target(self, intent) -> Trade:
        target = UUID(intent["id"])
        trade = next((t for t in self.trades if t.id == target), None)
        if trade is None:
            trade = await self.session.scalar(select(Trade).where(Trade.id == target, Trade.user_id == self.user_id))
        if trade is None:
            raise APIError("not_found", "Order not found", 404)
        if intent["action"] == "cancel":
            _require_pending(trade)
        elif trade.product != "futures" or trade.status != "ACTIVE":
            raise APIError("not_active", "No active perpetual position", 409)
        return trade

    async def _manage(self, wallet, trade, intent, now):
        action = intent["action"]
        if action == "cancel":
            return await self._cancel(wallet, trade, now)
        frame = self.frame(trade.symbol, now).require(now)
        if action == "close":
            size = Decimal(intent["quantity"]) if intent.get("quantity") else trade.quantity
            return self._close(wallet, trade, frame, now, "CLOSED", size)
        plan = trade.plan or {}
        if plan.get("exit"):
            raise APIError("not_active", "An automatic close is already in progress", 409)
        if action == "margin":
            if is_cross(trade):
                raise APIError("cross_margin", "Cross margin already shares the trading balance", 409)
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

    async def _dispatch(self, wallet, intent, decision: CommandDecision) -> Entry:
        now, target = decision.at, decision.target
        if intent["action"] == "replace":
            # Only a successful replacement may reuse the old reservation.
            cancelled = await self._cancel(wallet, target, now, reason="replaced")
            entry = await self._place(wallet, decision.placement, now)
            replacement_id = entry.detail.get("parent_id") or str(entry.trade_id)
            cancelled.detail = {**cancelled.detail, "replaced_by_order_id": replacement_id}
            entry.detail = {**entry.detail, "replaces_order_id": str(target.id)}
        elif target is not None:
            entry = await self._manage(wallet, target, intent, now)
        elif decision.opening is not None:
            entry = await Copier(self, wallet, now).start(intent, decision.opening)
        elif intent["action"] == "place":
            entry = await self._place(wallet, intent, now)
        elif intent["action"] == "copy_control":
            entry = await Copier(self, wallet, now).control(intent)
        elif intent["action"] == "strategy_portfolio":
            entry = await Copier(self, wallet, now).portfolio(intent)
        elif intent["action"] == "reward":
            from .community import claim

            entry = await claim(self, wallet, intent["reward"], now)
        elif intent["action"] == "asset":
            entry = await assets.move(self, wallet, intent, now)
        else:
            raise APIError("invalid_action", "Unknown command")
        return entry

    def _decision_tick(self, quoted_at: int, now: int, allow_refresh: bool) -> int:
        # The execution tick is rounded. The 16-second age limit is not.
        observed = self.clock()
        tick = observed - observed % self.tape.tick
        if (quoted_at > tick or observed - quoted_at > 16
                or tick < now or (not allow_refresh and tick != now)):
            raise APIError("stale_price", "Refresh the price before trading", 409)
        return tick

    async def _preflight(self, wallet, intent, now, policy, allow_refresh) -> CommandDecision:
        """Read-only checks after replay. No part of the new command has been staged."""
        from .discipline import refusal

        target, placement = None, intent
        if intent["action"] == "replace":
            target, placement = advanced.replacement(self.trades, intent)
            # A sell edit may have to load the old reservation. Finish that
            # read before the final clock check, never between the two legs.
            if target.symbol not in self._inventory:
                self._inventory[target.symbol] = await self.session.get(Holding, (self.user_id, target.symbol))
        elif intent["action"] in ("cancel", "close", "margin", "protect"):
            target = await self._management_target(intent)
        blocked = await refusal(self, placement, now, policy)
        if blocked:
            raise blocked
        tick = self._decision_tick(intent["quoted_at"], now, allow_refresh) if "quoted_at" in intent else now
        opening = None
        if tick == now and intent["action"] in ("copy_start", "strategy_start", "trader_copy", "fill_copy", "bot_start"):
            # Do not fund a plan until the completed analysis has passed the
            # same clock and settlement checks as a manual trade.
            opening = await Copier(self, wallet, now).prepare_start(intent)
            tick = self._decision_tick(intent["quoted_at"], now, allow_refresh)
        return CommandDecision(tick, target, placement, opening)

    async def _apply(self, wallet, request_id, intent, decision, guard) -> Entry:
        available = wallet.available
        entry = await self._dispatch(wallet, intent, decision)
        if guard and intent["action"] != "close" and available - wallet.available > guard.free:
            code = "risk_stale" if guard.stale else "cross_margin"
            raise APIError(code, "Trading cash is backing open cross positions", 409)
        if intent["action"] == "place" and intent.get("margin_mode") == "cross":
            after = risk.cross_pool(self, wallet, self.trades, decision.at)
            if after and after.buffer <= 0:
                raise APIError("cross_margin", "The new position would exhaust cross margin", 409)
            if after and entry.kind == "OPEN":
                self._warn(entry.trade, decision.at, after.edges)
        entry.request_id, entry.intent = request_id, intent
        return entry

    async def execute(self, request_id: UUID, intent: dict) -> dict:
        symbol = intent.get("symbol") if intent.get("product") == "spot" else None
        if intent["action"] == "asset" and intent.get("operation") == "convert":
            pair = assets.CRYPTO.get(intent["from_asset"]) or assets.CRYPTO.get(intent["to_asset"])
            if pair:
                symbol = pair.symbol
        admitted = self._admitted
        with self.phase("order.wallet"):
            wallet, _ = await self._lock()
            before_replay = wallet.sequence
        with self.phase("order.prepare"):
            active, previous, policy, holding = await command_state.load(self.session, self.user_id, request_id, symbol)
            if symbol:
                self._inventory[symbol] = holding
            # Waiting for state must not freeze the command's execution tick.
            observed = self.clock()
            now = observed - observed % self.tape.tick
            current, guard = await self._settle(wallet, now, active)
        if previous:
            command_receipts.verify_intent(previous, intent)
            entry = previous
        else:
            with self.phase("order.risk"):
                # If settlement or policy reads crossed a tick, refresh the
                # entire snapshot once. Never trade on mixed mark/risk times
                # or keep a wallet locked retrying an overloaded service.
                for allow_refresh in (True, False):
                    try:
                        decision = await self._preflight(wallet, intent, now, policy, allow_refresh)
                    except APIError:
                        # Persist replayed fills on a read-only refusal. Keep
                        # settlement and command mutation outside this handler.
                        await self.session.commit()
                        raise
                    if decision.at == now:
                        break
                    now = decision.at
                    self.frames.clear()
                    current, guard = await self._settle(wallet, now, current)
            with self.phase("order.match"):
                # No extra SQL on the common path without an earlier posting.
                if wallet.sequence == before_replay:
                    entry = await self._apply(wallet, request_id, intent, decision, guard)
                else:
                    async with _after_settlement(self.session):
                        if "quoted_at" in intent:
                            self._decision_tick(intent["quoted_at"], now, allow_refresh=False)
                        entry = await self._apply(wallet, request_id, intent, decision, guard)
        with self.phase("order.commit"):
            if (admitted and admitted[0] is self.session.get_transaction() and admitted[1] is wallet
                    and not previous and intent["action"] in ("place", "cancel")):
                await post_single_spot(self.session, wallet, entry, self._inventory.get(symbol))
            await self.session.commit()
        return command_receipts.receipt(entry, replayed=bool(previous))
