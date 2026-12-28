"""Bot decisions and durable cursors. Cash and depth are owned by Copier."""

from decimal import Decimal
from typing import Protocol

import numpy as np

from ..errors import APIError
from ..strategy.templates import DcaEvaluator
from .account_context import AccountContext
from .catalogue import PAIRS, QUANTITY_STEP, SPOT_FEE
from .leaders import STEP
from .models import CopyPlan, Entry
from .rules import number
from .strategies import SYMBOLS
from .tape import Frame, close_wait


class BotActions(Protocol):
    """Capabilities a bot can ask the wallet owner to execute."""

    end: int

    def note(self, p: CopyPlan, status: str, reason: str, **facts) -> None: ...
    def record(self, p: CopyPlan, kind: str) -> Entry: ...
    def fill(self, p: CopyPlan, frame: Frame, buy: bool, target: Decimal = ..., *, limit=None) -> None: ...


def setup(intent: dict, exchange: AccountContext, now: int) -> dict:
    symbol = intent["symbol"]
    if symbol not in SYMBOLS:
        raise APIError("invalid_strategy", "Only spot crypto pairs support automation")
    frame = exchange.frame(symbol, now).require(now)
    if intent["bot"] == "dca":
        return {"origin": "bot", "bot": "dca", "interval_bars": intent["interval_bars"]}

    pair = PAIRS[symbol]
    low, high = Decimal(intent["lower"]), Decimal(intent["upper"])
    count, fixed = intent["count"], Decimal(intent["fixed"])
    if not (0 < low < frame.quote.ask < high and fixed * count <= Decimal(intent["budget"])
            and low % pair.price_step == 0 and high % pair.price_step == 0
            and high * QUANTITY_STEP * (1 + SPOT_FEE) <= fixed):
        raise APIError("invalid_strategy", "Check grid bounds, tick precision, size and budget")
    # NumPy's equal spacing on integer exchange ticks, with both endpoints
    # exact. Input values are capped at 1e9 USDT with at most 5 tick decimals.
    start, width = int(low / pair.price_step), int((high - low) / pair.price_step)
    ticks = start + np.arange(count + 1, dtype=np.int64) * width // count
    levels = [pair.price(i) for i in ticks]
    if any(a * (1 + SPOT_FEE) >= b * (1 - SPOT_FEE) for a, b in zip(levels, levels[1:])):
        raise APIError("invalid_strategy", "Widen the grid spacing to cover both spot fees")
    return {
        "origin": "bot", "bot": "grid", "levels": [number(x) for x in levels],
        "lots": ["0"] * count, "armed": [frame.quote.ask > x for x in levels[:-1]],
    }


def summary(spec: dict, last_bar: int, status: str = "RUNNING") -> dict:
    """Use identical price levels and schedule for the draft and funded plan."""
    if spec["bot"] == "dca":
        interval = spec["interval_bars"]
        period = interval * STEP
        return {"bot_settings": {"bot": "dca", "interval_bars": interval},
                "next_at": (last_bar // period + 1) * period if status == "RUNNING" else None}
    levels = spec["levels"]
    return {
        "bot_settings": {"bot": "grid", "lower": levels[0], "upper": levels[-1], "count": len(levels) - 1},
        "grid": [] if status == "EXITING" else [
            {"buy": levels[i], "sell": levels[i + 1], "quantity": qty, "armed": spec["armed"][i]}
            for i, qty in enumerate(spec["lots"])
        ],
    }


def resume(plan: CopyPlan, frame: Frame, now: int) -> None:
    """No retroactive buys across a pause. Preserve all previously filled lots."""
    plan.last_bar = now
    ask = frame.require(now).quote.ask
    plan.spec = {**plan.spec, "armed": [ask > Decimal(x) for x in plan.spec["levels"][:-1]]}


def advance(copier: BotActions, plan: CopyPlan, frame: Frame) -> None:
    spec = plan.spec
    if spec["bot"] == "dca":
        if plan.last_bar >= copier.end:
            return
        if reason := close_wait(frame, copier.end):
            return copier.note(plan, "waiting", reason, frame=frame, bar_end=copier.end)
        plan.last_bar = copier.end
        if DcaEvaluator.due(copier.end // STEP, spec["interval_bars"]):
            if plan.cash < plan.fixed:
                plan.reason = "TOO_SMALL"
                entry = copier.record(plan, "COPY_SKIP")
                copier.note(plan, "blocked", plan.reason, frame=frame, bar_end=copier.end,
                            side="BUY", sequence=entry.sequence)
            else:
                plan.reason = "SIGNAL"
                copier.fill(plan, frame, True)
        else:
            copier.note(plan, "hold", "NOT_DUE", frame=frame, bar_end=copier.end)
        return

    if frame.at <= plan.last_bar:
        return
    levels = [Decimal(x) for x in spec["levels"]]
    lots, armed = list(spec["lots"]), list(spec["armed"])
    # A rung owns at most one lot. Sell occupied rungs in ascending target
    # order, buy empty ones in descending price order. Never invent a path
    # through skipped samples or cross a rung's executable limit.
    for buy in (False, True):
        indices = range(len(lots))
        for i in reversed(indices) if buy else indices:
            qty = Decimal(lots[i])
            if buy:
                if qty:
                    continue
                if frame.quote.ask > levels[i]:
                    armed[i] = True
                    continue
                if not armed[i]:
                    continue
                limit = levels[i]
            else:
                if not qty or frame.quote.bid < levels[i + 1]:
                    continue
                limit = levels[i + 1]
            plan.last_bar, plan.reason = frame.at, "SIGNAL"
            before = plan.quantity
            copier.fill(plan, frame, buy, qty, limit=limit)
            remaining = qty + (plan.quantity - before)
            lots[i] = number(remaining)
            if not remaining:
                armed[i] = True
    if armed != spec["armed"] or lots != spec["lots"]:
        plan.spec = {**spec, "lots": lots, "armed": armed}
    if frame.at > plan.last_bar:
        copier.note(plan, "hold", "GRID_IDLE", frame=frame)
