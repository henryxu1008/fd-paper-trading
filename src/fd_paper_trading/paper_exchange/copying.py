"""Opt-in copy trading. Cash, fills and signal cursors commit under the same wallet lock."""

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import select

from ..api.errors import APIError
from .catalogue import GRANT, PAIRS, QUANTITY_STEP
from .leaders import EXAMPLES, STEP, example
from .matching import buy_size, fill_facts, settle_spot, walk
from .models import CopyPlan, Wallet
from .rules import ZERO, cash, number
from .tape import Frame

if TYPE_CHECKING:
    from .service import Exchange


async def active(exchange: "Exchange") -> list[CopyPlan]:
    return list(await exchange.session.scalars(
        select(CopyPlan).where(CopyPlan.user_id == exchange.user_id, CopyPlan.status != "STOPPED")
        .order_by(CopyPlan.started_at, CopyPlan.leader)
    ))


def value(plan: CopyPlan, frame: Frame) -> Decimal:
    return plan.cash + cash(frame.mark * plan.quantity)


def summary(plan: CopyPlan, frame: Frame) -> dict:
    equity = value(plan, frame)
    return {
        "id": str(plan.id), "leader": plan.leader, "symbol": plan.symbol, "status": plan.status,
        "budget": number(plan.budget), "cash": number(plan.cash), "quantity": number(plan.quantity),
        "avg_price": number(plan.avg_price), "mark": number(frame.mark), "fresh": frame.tradable,
        "equity": number(equity), "pnl": number(equity - plan.budget), "fees": number(plan.fees),
        "realized_pnl": number(plan.realized_pnl), "fills": plan.fills, "fixed": number(plan.fixed),
        "stop_pct": number(plan.stop_pct), "take_pct": number(plan.take_pct),
        "started_at": plan.started_at, "last_bar": plan.last_bar, "reason": plan.reason,
    }


class Copier:
    def __init__(self, exchange: "Exchange", wallet: Wallet, now: int):
        self.exchange = exchange
        self.wallet = wallet
        self.now = now
        self.end = now - now % STEP

    def record(self, p: CopyPlan, kind: str, change=ZERO, **facts):
        return self.exchange._book(
            self.wallet, None, kind, change, self.now, leader=p.leader, copy_id=str(p.id),
            symbol=p.symbol, product="spot", source=self.exchange.tape.name,
            copy_cash=number(p.cash), copy_quantity=number(p.quantity), signal_at=p.last_bar,
            budget=number(p.budget), reason=p.reason, **facts,
        )

    def finish(self, p: CopyPlan):
        proceeds, p.cash = p.cash, ZERO
        p.status = "STOPPED"
        return self.record(p, "COPY_STOP", proceeds, plan_pnl=number(proceeds - p.budget))

    def fill(self, p: CopyPlan, frame: Frame, buy: bool, target=ZERO):
        if buy:
            # The minimum applies to the requested budget, before subtracting
            # fees or rounding lots. A 1 USDT cap must still be executable.
            cap = min(p.cash, p.fixed or p.cash)
            scaled = (target * p.budget / GRANT).quantize(QUANTITY_STEP, rounding="ROUND_DOWN")
            if cap < 1 or (not p.fixed and scaled * frame.quote.ask < 1):
                p.reason = "TOO_SMALL"
                return self.record(p, "COPY_SKIP")
            size = buy_size(self.wallet, frame, cap)
            if not p.fixed:
                size = min(size, scaled)
            if not size:
                p.reason = "NO_DEPTH"
                return self.record(p, "COPY_SKIP")
        else:
            size = p.quantity
        result = walk(self.wallet, frame, buy, size)
        if not result.filled_quantity:
            if buy:
                p.reason = "NO_DEPTH"
                return self.record(p, "COPY_SKIP")
            return None
        side = "BUY" if buy else "SELL"
        facts = fill_facts(result)
        change, fee, realized = settle_spot(p, PAIRS[p.symbol], side, facts)
        p.cash += change
        p.fees += fee
        p.fills += 1
        entry = self.record(p, "COPY_" + side, fee=fee, side=side, copy_change=number(change),
                            realized_pnl=None if buy else number(realized), sample=frame.at, **facts)
        if not buy and not p.quantity:
            if p.status == "EXITING":
                return self.finish(p)
            p.status = "RUNNING"
        return entry

    async def start(self, intent: dict):
        leader = intent["leader"]
        if leader not in EXAMPLES:
            raise APIError("not_found", "Unknown demo trader", 404)
        budget = Decimal(intent["budget"])
        fixed, stop, take = (Decimal(intent[k]) if k in intent else None
                             for k in ("fixed", "stop_pct", "take_pct"))
        if (budget < 10 or (fixed is not None and not 1 <= fixed <= budget)
                or (stop is not None and not 0 < stop < 100) or (take is not None and take <= 0)):
            raise APIError("invalid_copy", "Check budget, buy size and protection percentages")
        if any(p.leader == leader for p in await active(self.exchange)):
            raise APIError("already_copying", "An active plan already exists", 409)
        symbol = EXAMPLES[leader][0]
        signal = await example(self.exchange.tape, leader, self.end)
        if not signal:
            raise APIError("feed_stale", "Waiting for completed candles", 409)
        frame = self.exchange.frame(symbol, self.now).require()
        p = CopyPlan(id=uuid4(), user_id=self.wallet.user_id, symbol=symbol, leader=leader,
                     status="RUNNING", budget=budget, cash=budget, fixed=fixed, stop_pct=stop,
                     take_pct=take, quantity=ZERO, avg_price=ZERO, cost_basis=ZERO,
                     realized_pnl=ZERO, fees=ZERO, fills=0, started_at=self.now, last_bar=self.end)
        self.exchange.session.add(p)
        entry = self.record(p, "COPY_START", -budget, fixed=number(fixed), stop_pct=number(stop),
                            take_pct=number(take), mirror=intent["mirror"])
        position = Decimal(signal["position"])
        if intent["mirror"] and position > 0:
            p.reason = "MIRROR"
            self.fill(p, frame, True, position)
        return entry

    async def control(self, intent: dict):
        plan = next((p for p in await active(self.exchange) if str(p.id) == intent["id"]), None)
        if not plan:
            raise APIError("not_found", "Unknown active plan", 404)
        operation = intent["operation"]
        if operation == "pause" and plan.status == "RUNNING":
            plan.status, plan.reason = "PAUSED", None
            return self.record(plan, "COPY_PAUSE")
        if operation == "resume" and plan.status == "PAUSED":
            plan.status, plan.last_bar, plan.reason = "RUNNING", self.end, None
            return self.record(plan, "COPY_RESUME")
        if operation != "stop" or plan.status == "EXITING":
            raise APIError("copy_state", "The plan has changed", 409)
        plan.status, plan.reason = "EXITING", "MANUAL"
        if not plan.quantity:
            return self.finish(plan)
        entry = self.record(plan, "COPY_EXIT")
        frame = self.exchange.frame(plan.symbol, self.now)
        if frame.tradable:
            self.fill(plan, frame, False)
        return entry

    async def advance(self, p: CopyPlan):
        """Run only on the worker. Never reconstruct missed trades at historical prices."""
        if p.status == "PAUSED" and not (p.stop_pct or p.take_pct):
            return
        if p.status == "RUNNING" and p.last_bar >= self.end and not (p.stop_pct or p.take_pct):
            return
        frame = self.exchange.frame(p.symbol, self.now)
        if not frame.tradable:
            return
        if p.status != "EXITING":
            pnl = value(p, frame) - p.budget
            if p.stop_pct and pnl * 100 <= -p.stop_pct * p.budget:
                p.status, p.reason = "EXITING", "STOP_LOSS"
            elif p.take_pct and pnl * 100 >= p.take_pct * p.budget:
                p.status, p.reason = "EXITING", "TAKE_PROFIT"
            if p.status == "EXITING":
                self.record(p, "COPY_EXIT")
        if p.status in ("EXITING", "SELLING"):
            if p.quantity:
                self.fill(p, frame, False)
            else:
                self.finish(p)
            return
        if p.status != "RUNNING" or p.last_bar >= self.end:
            return
        signal = await example(self.exchange.tape, p.leader, self.end)
        if not signal:
            return
        p.last_bar = self.end
        delta = Decimal(signal["delta"])
        if p.quantity and Decimal(signal["position"]) == 0:
            p.status, p.reason = "SELLING", "SIGNAL"
            self.fill(p, frame, False)
        elif delta > 0 and (not p.quantity or signal["template"] == "dca"):
            p.reason = "SIGNAL"
            self.fill(p, frame, True, delta)
