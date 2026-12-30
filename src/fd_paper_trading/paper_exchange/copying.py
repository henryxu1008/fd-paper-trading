"""Opt-in copy trading. Cash, fills and signal cursors commit under the same wallet lock."""

from decimal import Decimal
from typing import NamedTuple
from uuid import uuid4

from sqlalchemy import select

from ..errors import APIError
from . import bots, copy_contracts, fill_channels, fill_copy, plan_diagnostics, strategies, strategy_decisions as decisions
from .account_context import AccountContext, LedgerWriter
from .catalogue import GRANT, PAIRS, QUANTITY_STEP
from .leaders import EXAMPLES, STEP, example
from .matching import arrival, buy_size, fill_facts, settle_spot, template_buy, walk
from .models import CopyPlan, Wallet
from .rules import ZERO, cash, number
from .tape import TRIAL_QUOTES, Frame, after_close, close_wait, source_for


class CopyQuoteChanged(APIError):
    """Retry an uncommitted decision without consuming the plan's bar."""


class Opening(NamedTuple):
    """An unattached plan. Its analysis may finish after the quote expires."""
    plan: CopyPlan
    frame: Frame
    position: Decimal


def active_query(owner):
    return select(CopyPlan).where(CopyPlan.user_id == owner, CopyPlan.status != "STOPPED")


async def active(exchange: AccountContext) -> list[CopyPlan]:
    return list(await exchange.session.scalars(
        active_query(exchange.user_id).order_by(CopyPlan.started_at, CopyPlan.leader)
    ))


def value(plan: CopyPlan, frame: Frame) -> Decimal:
    if fill_copy.enabled(plan) and plan.spec["product"] == "futures":
        return copy_contracts.value(plan, frame.mark)
    return plan.cash + cash(frame.mark * plan.quantity / PAIRS[plan.symbol].quote_per_usdt)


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
    if fill_copy.enabled(plan):
        settings = fill_copy.summary(plan, frame)
    elif strategies.origin(plan) == "bot":
        settings = bots.summary(plan.spec, plan.last_bar, plan.status)
    elif plan.spec:
        settings = {"params": plan.spec["params"]}
        if strategies.origin(plan) == "strategy":
            settings.update(version=plan.spec.get("version", 1), release=str(decisions.release(plan)))
    if not fill_copy.enabled(plan) and strategies.origin(plan) in ("copy", "trader") and plan.status == "RUNNING":
        settings["next_signal_at"] = plan.last_bar + STEP
    return {
        **strategies.metadata(plan), **settings,
        "id": str(plan.id), "leader": plan.leader, "symbol": plan.symbol, "status": plan.status,
        "budget": number(plan.budget), "cash": number(plan.cash), "quantity": number(plan.quantity),
        "avg_price": number(plan.avg_price), "mark": number(frame.mark), "fresh": frame.tradable,
        "equity": number(equity), "pnl": number(equity - plan.budget), "fees": number(plan.fees),
        "realized_pnl": number(plan.realized_pnl), "fills": plan.fills, "fixed": number(plan.fixed),
        "stop_pct": number(plan.stop_pct), "take_pct": number(plan.take_pct),
        "started_at": plan.started_at, "last_bar": plan.last_bar, "reason": plan.reason,
        "diagnostics": plan_diagnostics.funded(plan),
    }


class Copier:
    def __init__(self, exchange: LedgerWriter, wallet: Wallet, now: int):
        self.exchange = exchange
        self.wallet = wallet
        self.now = now
        self.end = now - now % STEP

    def note(self, p, status, reason, **facts):
        plan_diagnostics.note(p, self.now, status, reason, **facts)

    def record(self, p: CopyPlan, kind: str, change=ZERO, *, evidence=None, **facts):
        if strategies.origin(p) == "strategy":
            facts.update(strategy_version=p.spec.get("version", 1), strategy_release=str(decisions.release(p)))
        product = "spot"
        if fill_copy.enabled(p):
            product = p.spec["product"]
            facts["mode"] = "fills"
        entry = self.exchange._book(
            self.wallet, None, kind, change, self.now, leader=p.leader, copy_id=str(p.id),
            symbol=p.symbol, product=product, source=source_for(self.exchange.tape, p.symbol),
            copy_cash=number(p.cash), copy_quantity=number(p.quantity),
            signal_at=p.spec.get("last_signal") if fill_copy.enabled(p) else p.last_bar,
            budget=number(p.budget), reason=p.reason, **(strategies.metadata(p) | facts),
        )
        if kind in ("COPY_START", "COPY_RESUME", "COPY_PAUSE"):
            status = "paused" if kind == "COPY_PAUSE" else "started"
            self.note(p, status, kind.removeprefix("COPY_"), sequence=entry.sequence)
        elif kind in ("COPY_EXIT", "COPY_STOP"):
            self.note(p, "exiting" if kind == "COPY_EXIT" else "stopped", p.reason,
                      sequence=entry.sequence, frame=evidence)
        return entry

    def finish(self, p: CopyPlan):
        proceeds, p.cash = p.cash, ZERO
        p.status = "STOPPED"
        decisions.end_shadow(p)
        return self.record(p, "COPY_STOP", proceeds, plan_pnl=number(proceeds - p.budget))

    def executable(self, symbol: str, frame: Frame) -> bool:
        if not frame.usable(self.now):
            return False
        if self.exchange.tape.name != TRIAL_QUOTES:
            return True
        now = self.exchange.clock()
        current = self.exchange.tape.frame(symbol, now)
        return current.at == frame.at and current.usable(now)

    def fill(self, p: CopyPlan, frame: Frame, buy: bool, target=ZERO, *, limit=None, signal=None):
        if self.exchange.tape.name == TRIAL_QUOTES:
            # Signal computation may yield across a publication, disconnect or
            # timeout. Recheck the same book outside the wallet's frame cache
            # immediately before the synchronous liquidity and journal writes.
            if not self.executable(p.symbol, frame):
                if not buy and p.status == "EXITING":
                    # Keep an explicit stop or protection exit armed.
                    self.note(p, "waiting", "FEED_STALE", frame=frame)
                    return None
                raise CopyQuoteChanged("feed_stale", "The copy decision needs a fresh quote", 409)
        side = "BUY" if buy else "SELL"
        bar_end = p.last_bar if limit is None and p.reason == "SIGNAL" else None
        context = dict(frame=frame, bar_end=bar_end, side=side, signal=number(signal))

        def unavailable(reason):
            # A pending sale retains its original exit trigger. No execution
            # and no wallet movement are recorded while waiting for bids.
            entry = None
            if buy or limit is not None:
                p.reason = reason
                if limit is None:
                    entry = self.record(p, "COPY_SKIP")
            status = "waiting" if reason == "NO_DEPTH" and not entry else "blocked"
            self.note(p, status, reason, sequence=entry.sequence if entry else None, **context)
            return entry

        partial = False
        if buy and strategies.origin(p) == "strategy" and p.reason == "SIGNAL":
            result, reason = template_buy(self.wallet, frame, target, p.cash)
            if not result:
                return unavailable(reason)
        elif buy:
            # The minimum applies to the requested budget, before subtracting
            # fees or rounding lots. A 1 USDT cap must still be executable.
            cap = min(p.cash, p.fixed or p.cash)
            scaled = target if p.spec else (target * p.budget / GRANT).quantize(QUANTITY_STEP, rounding="ROUND_DOWN")
            if cap < 1 or (not p.fixed and scaled * frame.quote.ask < 1):
                return unavailable("TOO_SMALL")
            size = buy_size(self.wallet, frame, cap)
            if not p.fixed:
                size = min(size, scaled)
            if not size:
                return unavailable("NO_DEPTH")
            result = walk(self.wallet, frame, True, size, limit)
        else:
            size = target if limit is not None else p.quantity
            result = walk(self.wallet, frame, False, size, limit)
            partial = result.filled_quantity < size
        if not result.filled_quantity:
            return unavailable("NO_DEPTH")
        facts = dict(fill_facts(result), **arrival(frame, side))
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
        self.note(p, "partial" if partial else "filled", p.reason, sequence=entry.sequence,
                  quantity=facts["quantity"], cash_change=number(change), fee=number(fee), **context)
        if not buy and not p.quantity:
            if p.status == "EXITING":
                return self.finish(p)
            p.status = "RUNNING"
        return entry

    def _source_pending(self, source):
        return source.last_bar != self.end

    async def _current_source(self, publication_id):
        """Claim this bar only after its publisher has decided. No funds move on a retry."""
        source = await strategies.source(self.exchange.session, publication_id)
        if not source or source.user_id == self.exchange.user_id:
            raise APIError("trader_unavailable", "Choose another active trader", 409)
        if self._source_pending(source):
            raise APIError("trader_pending", "Wait for the source strategy to finish this bar", 409)
        return source

    async def _setup(self, intent: dict):
        if intent["action"] == "fill_copy":
            return await fill_channels.subscribe(self.exchange, intent)
        if intent["action"] == "bot_start":
            return uuid4().hex, bots.setup(intent, self.exchange, self.now), intent["symbol"], ZERO
        if intent["action"] == "strategy_start":
            run = await strategies.backtest(self.exchange.tape, intent, self.end)
            spec = {"origin": "strategy", "template": run["template"], "params": run["params"]}
            return uuid4().hex, spec, run["symbol"], Decimal(run["position"])
        if intent["action"] == "trader_copy":
            source = await self._current_source(intent["id"])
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

    async def prepare_start(self, intent: dict) -> Opening:
        budget, fixed, stop, take = funding(intent)
        plans = await active(self.exchange)
        if intent["action"] != "copy_start" and sum(p.spec is not None for p in plans) >= strategies.MAX_FUNDED_PLANS:
            raise APIError("plan_limit", f"Up to {strategies.MAX_FUNDED_PLANS} funded strategy or trader plans", 409)
        leader, spec, symbol, position = await self._setup(intent)
        if any(p.leader == leader for p in plans):
            raise APIError("already_copying", "An active plan already exists", 409)
        frame = self.exchange.frame(symbol, self.now).require(self.now)
        if intent["mirror"] and position > 0 and not after_close(frame, self.end):
            raise APIError("feed_stale", "Waiting for depth after the candle close", 409)
        p = CopyPlan(id=uuid4(), user_id=self.wallet.user_id, symbol=symbol, leader=leader, spec=spec,
                     status="RUNNING", publication=None, budget=budget, cash=budget, fixed=fixed, stop_pct=stop,
                     take_pct=take, quantity=ZERO, avg_price=ZERO, cost_basis=ZERO,
                     realized_pnl=ZERO, fees=ZERO, fills=0, started_at=self.now, last_bar=self.end)
        return Opening(p, frame, position)

    async def start(self, intent: dict, opening: Opening):
        p, frame, position = opening
        self.exchange.session.add(p)
        if strategies.origin(p) == "strategy":
            await self.exchange.session.flush()
            self.exchange.session.add(decisions.version(p, self.now))
        metadata = {}
        if fill_copy.enabled(p):
            p.last_bar = self.now
            metadata.update(leverage=p.spec["leverage"], slippage_pct=p.spec["slippage_pct"])
        if p.spec and p.spec.get("bot") == "grid":
            p.last_bar = self.now
        if strategies.origin(p) == "bot":
            metadata["bot_settings"] = bots.summary(p.spec, p.last_bar)["bot_settings"]
        entry = self.record(p, "COPY_START", -p.budget, fixed=number(p.fixed), stop_pct=number(p.stop_pct),
                            take_pct=number(p.take_pct), mirror=intent["mirror"], **metadata)
        if fill_copy.enabled(p):
            self.note(p, "waiting", "WAIT_FILL")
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
        return await self._control(plan, intent)

    async def portfolio(self, intent: dict):
        """Check every selection under the wallet lock before changing any of them."""
        requested = {row["id"]: row for row in intent["plans"]}
        if len(requested) != len(intent["plans"]):
            raise APIError("copy_state", "Each strategy can only be selected once", 409)
        selected = [p for p in await active(self.exchange)
                    if str(p.id) in requested and strategies.origin(p) == "strategy"]
        if not selected or len(selected) != len(requested):
            raise APIError("not_found", "Unknown personal strategy", 404)
        expected = "RUNNING" if intent["operation"] == "pause" else "PAUSED"
        if self.wallet.sequence != intent["expected_sequence"] or any(
            p.status != expected or requested[str(p.id)]["release"] != str(decisions.release(p))
            or requested[str(p.id)]["last_bar"] != p.last_bar for p in selected
        ):
            raise APIError("copy_state", "Review the current strategy portfolio again", 409)
        # Preserve each plan's normal lifecycle entry, including publication
        # withdrawal. The final sequence is the receipt for the entire command.
        for plan in selected:
            entry = await self._control(plan, intent)
        entry.detail = {**entry.detail, "portfolio_ids": [str(p.id) for p in selected]}
        return entry

    async def _control(self, plan: CopyPlan, intent: dict):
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
            if fill_copy.enabled(plan):
                return await fill_copy.resume(self, plan)
            exit_due = False
            if strategies.origin(plan) == "trader":
                source = await self._current_source(plan.leader)
                # Do not replay paused buys. A held follower whose publisher
                # has since gone flat still owes an exit at the next live bid.
                exit_due = plan.quantity > 0 and plan.last_bar < self.end and not source.holding
            # A replay clock can regress while paused. Never reopen a bar
            # already claimed by this plan or its isolated shadow.
            plan.status, plan.last_bar, plan.reason = "RUNNING", max(plan.last_bar, self.end), None
            if exit_due:
                plan.status, plan.reason = "SELLING", "SIGNAL"
            shadow = plan.spec and plan.spec.get("shadow")
            if shadow and not shadow.get("selling"):
                next_at = max(shadow.get("next_at", 0), plan.last_bar + STEP)
                plan.spec = dict(plan.spec, shadow=dict(shadow, next_at=next_at))
            if plan.spec and plan.spec.get("bot") == "grid":
                bots.resume(plan, self.exchange.frame(plan.symbol, self.now), max(self.now, plan.last_bar))
            return self.record(plan, "COPY_RESUME")
        if operation != "stop" or plan.status == "EXITING":
            raise APIError("copy_state", "The plan has changed", 409)
        if fill_copy.enabled(plan):
            return fill_copy.Follower(self, plan).stop("MANUAL")
        if plan.publication:
            await self._withdraw(plan)
        plan.status, plan.reason = "EXITING", "MANUAL"
        decisions.end_shadow(plan)
        if not plan.quantity:
            return self.finish(plan)
        entry = self.record(plan, "COPY_EXIT")
        frame = self.exchange.frame(plan.symbol, self.now)
        if frame.usable(self.now):
            self.fill(plan, frame, False)
        else:
            self.note(plan, "waiting", "FEED_STALE", frame=frame)
        return entry

    async def advance(self, p: CopyPlan):
        """Run only on the worker. Never reconstruct missed trades at historical prices."""
        if fill_copy.enabled(p):
            return await fill_copy.Follower(self, p).advance()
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
        if not frame.usable(self.now):
            if shadow and p.status in ("RUNNING", "SELLING") and shadow.get("next_at", 0) <= self.now:
                self.note(p, "waiting", "FEED_STALE", shadow=True, frame=frame,
                          bar_end=shadow["last_bar"] if shadow.get("selling") else self.end)
            # Monitoring protections or handling a shadow retry does not
            # imply the funded plan has another bar to evaluate.
            if p.status in ("SELLING", "EXITING"):
                self.note(p, "waiting", "FEED_STALE", frame=frame,
                          bar_end=p.last_bar if p.status == "SELLING" else None)
            elif p.status == "RUNNING" and (grid or p.last_bar < self.end):
                self.note(p, "waiting", "FEED_STALE", frame=frame, bar_end=None if grid else self.end)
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
                self.record(p, "COPY_EXIT", evidence=frame)
        if shadow and p.status in ("RUNNING", "SELLING"):
            await decisions.advance_shadow(self.exchange, self.wallet, p, self.end, frame, now=self.now)
        if p.status in ("EXITING", "SELLING"):
            if p.status == "SELLING" and (reason := close_wait(frame, p.last_bar)):
                self.note(p, "waiting", reason, frame=frame, bar_end=p.last_bar)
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
        if p.status != "RUNNING" or p.last_bar >= self.end:
            return
        context = dict(frame=frame, bar_end=self.end)
        if reason := close_wait(frame, self.end):
            return self.note(p, "waiting", reason, **context)
        observation = None
        if source:
            if self._source_pending(source):
                return self.note(p, "waiting", "SOURCE_PENDING", **context)
            sell = not source.holding
            delta = Decimal(source.spec.get("last_buy") == self.end and not sell)
            dca = source.spec["template"] == "dca"
        elif p.spec:
            observation = await decisions.decide(self.exchange.tape, p, self.end)
            if not observation:
                return self.note(p, "waiting", "CANDLES_MISSING", **context)
            delta = Decimal(observation.result["signal"])
            sell = delta < 0
            dca = p.spec["template"] == "dca"
        else:
            signal = await example(self.exchange.tape, p.leader, self.end)
            if not signal:
                return self.note(p, "waiting", "CANDLES_MISSING", **context)
            delta = Decimal(signal["delta"])
            sell = Decimal(signal["position"]) == 0
            dca = signal["template"] == "dca"
        p.last_bar = self.end
        entry = None
        signed = delta if observation else None
        if p.quantity and sell:
            p.status, p.reason = "SELLING", "SIGNAL"
            entry = self.fill(p, frame, False, signal=signed)
        elif delta > 0 and (not p.quantity or dca):
            p.reason = "SIGNAL"
            entry = self.fill(p, frame, True, delta, signal=signed)
        else:
            self.note(p, "hold", "NO_SIGNAL", signal=number(signed), **context)
        if observation:
            filled = entry and entry.kind in ("COPY_BUY", "COPY_SELL")
            observation.sequence = entry.sequence if filled else None
            decisions.finish(observation, frame, facts=entry.detail if filled else None,
                             fee=entry.fee if filled else None, pending=p.status == "SELLING",
                             reason=p.reason if entry else "NO_DEPTH" if sell else None)
            self.exchange.session.add(observation)
