"""Opt-in copy trading. Cash, fills and signal cursors commit under the same wallet lock."""

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import select

from ..api.errors import APIError
from . import bots, strategies, strategy_decisions as decisions
from .catalogue import GRANT, PAIRS, QUANTITY_STEP
from .leaders import EXAMPLES, STEP, example
from .matching import buy_size, fill_facts, settle_spot, template_buy, walk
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


def funding(intent: dict):
    """Validate the same plan budget for previews and funded commands."""
    budget = Decimal(intent["budget"])
    fixed, stop, take = (Decimal(intent[k]) if k in intent else None
                         for k in ("fixed", "stop_pct", "take_pct"))
    if (budget < 10 or (fixed is not None and not 1 <= fixed <= budget)
            or (stop is not None and not 0 < stop < 100) or (take is not None and take <= 0)):
        raise APIError("invalid_copy", "Check budget, buy size and protection percentages")
    return budget, fixed, stop, take


def summary(plan: CopyPlan, frame: Frame) -> dict:
    equity = value(plan, frame)
    settings = {}
    if strategies.origin(plan) == "bot":
        settings = bots.summary(plan.spec, plan.last_bar, plan.status)
    elif plan.spec:
        settings = {"params": plan.spec["params"]}
    return {
        **strategies.metadata(plan), **settings,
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
        if strategies.origin(p) == "strategy":
            facts.update(strategy_version=p.spec.get("version", 1), strategy_release=str(decisions.release(p)))
        return self.exchange._book(
            self.wallet, None, kind, change, self.now, leader=p.leader, copy_id=str(p.id),
            symbol=p.symbol, product="spot", source=self.exchange.tape.name,
            copy_cash=number(p.cash), copy_quantity=number(p.quantity), signal_at=p.last_bar,
            budget=number(p.budget), reason=p.reason, **(strategies.metadata(p) | facts),
        )

    def finish(self, p: CopyPlan):
        proceeds, p.cash = p.cash, ZERO
        p.status = "STOPPED"
        decisions.end_shadow(p)
        return self.record(p, "COPY_STOP", proceeds, plan_pnl=number(proceeds - p.budget))

    def fill(self, p: CopyPlan, frame: Frame, buy: bool, target=ZERO, *, limit=None):
        if buy and strategies.origin(p) == "strategy" and p.reason == "SIGNAL":
            result, reason = template_buy(self.wallet, frame, target, p.cash)
            if not result:
                p.reason = reason
                return self.record(p, "COPY_SKIP")
        elif buy:
            # The minimum applies to the requested budget, before subtracting
            # fees or rounding lots. A 1 USDT cap must still be executable.
            cap = min(p.cash, p.fixed or p.cash)
            scaled = target if p.spec else (target * p.budget / GRANT).quantize(QUANTITY_STEP, rounding="ROUND_DOWN")
            if cap < 1 or (not p.fixed and scaled * frame.quote.ask < 1):
                p.reason = "TOO_SMALL"
                if limit is not None:
                    return None
                return self.record(p, "COPY_SKIP")
            size = buy_size(self.wallet, frame, cap)
            if not p.fixed:
                size = min(size, scaled)
            if not size:
                p.reason = "NO_DEPTH"
                if limit is not None:
                    return None
                return self.record(p, "COPY_SKIP")
            result = walk(self.wallet, frame, True, size, limit)
        else:
            size = target if limit is not None else p.quantity
            result = walk(self.wallet, frame, False, size, limit)
        if not result.filled_quantity:
            if limit is not None:
                p.reason = "NO_DEPTH"
                return None
            if buy:
                p.reason = "NO_DEPTH"
                return self.record(p, "COPY_SKIP")
            return None
        side = "BUY" if buy else "SELL"
        facts = fill_facts(result)
        if limit is not None:
            facts["limit_price"] = number(limit)
            if not buy:
                facts["remaining"] = number(size - result.filled_quantity)
        change, fee, realized = settle_spot(p, PAIRS[p.symbol], side, facts)
        p.cash += change
        p.fees += fee
        p.fills += 1
        if buy and strategies.origin(p) == "strategy":
            # Publish only successful strategy buys, never a rejected signal,
            # private manual fill, or the entire trading account's holdings.
            p.spec = {**p.spec, "last_buy": p.last_bar}
        entry = self.record(p, "COPY_" + side, fee=fee, side=side, copy_change=number(change),
                            realized_pnl=None if buy else number(realized), sample=frame.at, **facts)
        if not buy and not p.quantity:
            if p.status == "EXITING":
                return self.finish(p)
            p.status = "RUNNING"
        return entry

    async def _setup(self, intent: dict):
        if intent["action"] == "bot_start":
            return uuid4().hex, bots.setup(intent, self.exchange, self.now), intent["symbol"], ZERO
        if intent["action"] == "strategy_start":
            run = await strategies.backtest(self.exchange.tape, intent, self.end)
            spec = {"origin": "strategy", "template": run["template"], "params": run["params"]}
            return uuid4().hex, spec, run["symbol"], Decimal(run["position"])
        if intent["action"] == "trader_copy":
            source = await strategies.source(self.exchange.session, intent["id"])
            if not source or source.user_id == self.exchange.user_id:
                raise APIError("trader_unavailable", "Choose another active trader", 409)
            spec = {"origin": "trader", "publication_id": source.id, "alias": source.alias,
                    "template": source.spec["template"], "params": strategies.public_params(source.spec)}
            # Follower size comes from their fixed USDT cap, not the publisher's quantity.
            return source.id, spec, source.symbol, Decimal(source.holding)
        leader = intent["leader"]
        if leader not in EXAMPLES:
            raise APIError("not_found", "Unknown demo trader", 404)
        signal = await example(self.exchange.tape, leader, self.end)
        if not signal:
            raise APIError("feed_stale", "Waiting for completed candles", 409)
        return leader, None, EXAMPLES[leader][0], Decimal(signal["position"])

    async def start(self, intent: dict):
        budget, fixed, stop, take = funding(intent)
        plans = await active(self.exchange)
        if intent["action"] != "copy_start" and sum(p.spec is not None for p in plans) >= 10:
            raise APIError("plan_limit", "Up to ten funded strategy or trader plans", 409)
        leader, spec, symbol, position = await self._setup(intent)
        if any(p.leader == leader for p in plans):
            raise APIError("already_copying", "An active plan already exists", 409)
        frame = self.exchange.frame(symbol, self.now).require()
        if intent["mirror"] and position > 0 and not decisions.after_close(frame, self.end):
            raise APIError("feed_stale", "Waiting for depth after the candle close", 409)
        p = CopyPlan(id=uuid4(), user_id=self.wallet.user_id, symbol=symbol, leader=leader, spec=spec,
                     status="RUNNING", publication=None, budget=budget, cash=budget, fixed=fixed, stop_pct=stop,
                     take_pct=take, quantity=ZERO, avg_price=ZERO, cost_basis=ZERO,
                     realized_pnl=ZERO, fees=ZERO, fills=0, started_at=self.now, last_bar=self.end)
        self.exchange.session.add(p)
        if strategies.origin(p) == "strategy":
            await self.exchange.session.flush()
            self.exchange.session.add(decisions.version(p, self.now))
        metadata = {}
        if spec and spec.get("bot") == "grid":
            p.last_bar = self.now
        if strategies.origin(p) == "bot":
            metadata["bot_settings"] = bots.summary(spec, p.last_bar)["bot_settings"]
        entry = self.record(p, "COPY_START", -budget, fixed=number(fixed), stop_pct=number(stop),
                            take_pct=number(take), mirror=intent["mirror"], **metadata)
        if intent["mirror"] and position > 0:
            p.reason = "MIRROR"
            self.fill(p, frame, True, position)
        return entry

    async def _withdraw(self, plan: CopyPlan):
        await self.exchange.session.delete(plan.publication)
        return self.record(plan, "COPY_UNPUBLISH")

    async def control(self, intent: dict):
        plan = next((p for p in await active(self.exchange) if str(p.id) == intent["id"]), None)
        if not plan:
            raise APIError("not_found", "Unknown active plan", 404)
        operation = intent["operation"]
        if operation == "publish":
            fields = await strategies.publish(self.exchange.session, plan, intent["alias"], self.now,
                                              share_performance=intent.get("share_performance", False))
            return self.record(plan, "COPY_PUBLISH", **fields)
        if operation == "unpublish" and plan.publication:
            return await self._withdraw(plan)
        if operation == "pause" and plan.status == "RUNNING":
            if plan.publication:
                await self._withdraw(plan)
            plan.status, plan.reason = "PAUSED", None
            return self.record(plan, "COPY_PAUSE")
        if operation == "resume" and plan.status == "PAUSED":
            if strategies.origin(plan) == "trader" and not await strategies.source(self.exchange.session, plan.leader):
                raise APIError("trader_unavailable", "This trader withdrew their listing", 409)
            plan.status, plan.last_bar, plan.reason = "RUNNING", self.end, None
            shadow = plan.spec and plan.spec.get("shadow")
            if shadow and not shadow.get("selling"):
                plan.spec = dict(plan.spec, shadow=dict(shadow, next_at=self.end + STEP))
            if plan.spec and plan.spec.get("bot") == "grid":
                bots.resume(plan, self.exchange.frame(plan.symbol, self.now), self.now)
            return self.record(plan, "COPY_RESUME")
        if operation != "stop" or plan.status == "EXITING":
            raise APIError("copy_state", "The plan has changed", 409)
        if plan.publication:
            await self._withdraw(plan)
        plan.status, plan.reason = "EXITING", "MANUAL"
        decisions.end_shadow(plan)
        if not plan.quantity:
            return self.finish(plan)
        entry = self.record(plan, "COPY_EXIT")
        frame = self.exchange.frame(plan.symbol, self.now)
        if frame.tradable:
            self.fill(plan, frame, False)
        return entry

    async def advance(self, p: CopyPlan):
        """Run only on the worker. Never reconstruct missed trades at historical prices."""
        source = None
        if strategies.origin(p) == "trader" and p.status != "EXITING":
            source = await strategies.source(self.exchange.session, p.leader)
            if not source:
                # Withdrawal supersedes pause and takes effect even on a stale
                # market. Liquidate residuals only at a fresh executable quote.
                p.status, p.reason = "EXITING", "SOURCE_ENDED"
                if not p.quantity:
                    self.finish(p)
                    return
                self.record(p, "COPY_EXIT")
        if p.status == "PAUSED" and not (p.stop_pct or p.take_pct):
            return
        grid = p.spec and p.spec.get("bot") == "grid"
        shadow = p.spec and p.spec.get("shadow")
        if (p.status == "RUNNING" and not grid and p.last_bar >= self.end and not (p.stop_pct or p.take_pct)
                and not (shadow and shadow.get("next_at", 0) <= self.now)):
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
                decisions.end_shadow(p)
                if p.publication:
                    await self._withdraw(p)
                self.record(p, "COPY_EXIT")
        if shadow and p.status in ("RUNNING", "SELLING"):
            await decisions.advance_shadow(self.exchange, self.wallet, p, self.end, frame)
        if p.status in ("EXITING", "SELLING"):
            if p.status == "SELLING" and not decisions.after_close(frame, p.last_bar):
                return
            if p.quantity:
                signal_exit = p.status == "SELLING" and strategies.origin(p) == "strategy"
                entry = self.fill(p, frame, False)
                if signal_exit and entry:
                    await decisions.continue_exit(self.exchange.session, p, frame, entry)
            else:
                self.finish(p)
            return
        if p.status == "RUNNING" and strategies.origin(p) == "bot":
            bots.advance(self, p, frame)
            return
        if p.status != "RUNNING" or p.last_bar >= self.end or not decisions.after_close(frame, self.end):
            return
        observation = None
        if source:
            if source.last_bar != self.end:
                return
            sell = not source.holding
            delta = Decimal(source.spec.get("last_buy") == self.end and not sell)
            dca = source.spec["template"] == "dca"
        elif p.spec:
            observation = await decisions.decide(self.exchange.tape, p, self.end)
            if not observation:
                return
            delta = Decimal(observation.result["signal"])
            sell = delta < 0
            dca = p.spec["template"] == "dca"
        else:
            signal = await example(self.exchange.tape, p.leader, self.end)
            if not signal:
                return
            delta = Decimal(signal["delta"])
            sell = Decimal(signal["position"]) == 0
            dca = signal["template"] == "dca"
        p.last_bar = self.end
        entry = None
        if p.quantity and sell:
            p.status, p.reason = "SELLING", "SIGNAL"
            entry = self.fill(p, frame, False)
        elif delta > 0 and (not p.quantity or dca):
            p.reason = "SIGNAL"
            entry = self.fill(p, frame, True, delta)
        if observation:
            filled = entry and entry.kind in ("COPY_BUY", "COPY_SELL")
            observation.sequence = entry.sequence if filled else None
            decisions.finish(observation, frame, facts=entry.detail if filled else None,
                             fee=entry.fee if filled else None, pending=p.status == "SELLING",
                             reason=p.reason if entry else "NO_DEPTH" if sell else None)
            self.exchange.session.add(observation)
