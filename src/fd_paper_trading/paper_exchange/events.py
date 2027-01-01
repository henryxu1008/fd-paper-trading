"""Find the next event in publication order, including triggers missed between polls."""

from decimal import Decimal

import numpy as np

from . import advanced, market
from .catalogue import PAIRS, TICK
from .matching import ENGINE
from .models import Trade
from .risk import isolated_breach
from .rules import FUNDING_INTERVAL, number, threshold
from .tape import Frame
from .timed_options import RETURN_KEY

PROTECTION = ("take_profit", "stop_loss", "trail_pct")


def _perpetual_event(trade: Trade, at: int, mark: Decimal) -> str | None:
    """An unfilled protection is still an open lot. Only liquidation preempts funding."""
    plan = trade.plan or {}
    if plan.get("exit") == "LIQUIDATED" or isolated_breach(trade, mark):
        return "LIQUIDATED"
    if plan.get("next_funding") and at >= plan["next_funding"]:
        return "FUNDING"
    return plan.get("exit")


def check(trade: Trade, frame: Frame) -> str | None:
    plan = trade.plan or {}
    if trade.product == "options":
        if RETURN_KEY in plan and not frame.usable(frame.at):
            return None
        return "EXPIRED" if frame.at >= trade.expires_at else None
    if trade.status == "PENDING" and plan.get("oco_limit"):
        buy = trade.side == "BUY"
        if not plan.get("oco_leg") and ENGINE.trigger_condition_met(frame.quote, trade.side, Decimal(plan["stop_price"])):
            return "OCO_STOP"
        if (frame.quote.ask <= trade.limit_price if buy else frame.quote.bid >= trade.limit_price):
            return "OCO_LIMIT" if not plan.get("oco_leg") else "MATCH"
        return None
    if trade.status == "PENDING" and not plan.get("oco"):
        if plan.get("next_at") and frame.at >= plan["next_at"]:
            return "SLICE"
        if "visible_quantity" in plan and not Decimal(plan["visible_quantity"]):
            return None
        buy = trade.side in ("LONG", "BUY")
        if plan.get("stop_price") and not plan.get("triggered_at"):
            if not ENGINE.trigger_condition_met(frame.quote, "BUY" if buy else "SELL", Decimal(plan["stop_price"])):
                return None
            return "TRIGGER"
        if not trade.limit_price or (
            frame.quote.ask <= trade.limit_price if buy else frame.quote.bid >= trade.limit_price
        ):
            return "MATCH"
        return None
    long = trade.side != "SHORT"
    if trade.product == "futures":
        reason = _perpetual_event(trade, frame.at, frame.mark)
        if reason == "FUNDING" and (not frame.usable(frame.at) or any(
            not frame.book.get(side) or Decimal(str(frame.book[side][0]["quantity"])) <= 0
            for side in ("bids", "asks")
        )):
            # A valuation-only sample cannot stand in for a funding book.
            # Keep next_funding due until the next executable publication.
            return None
        if reason:
            return reason
    elif plan.get("exit"):
        return plan["exit"]
    for field, reason in (("stop_loss", "STOP_LOSS"), ("take_profit", "TAKE_PROFIT")):
        if plan.get(field):
            edge = Decimal(plan[field])
            if (frame.mark <= edge if (field == "stop_loss") == long else frame.mark >= edge):
                return reason
    if plan.get("trail_pct"):
        extreme = Decimal(plan.get("extreme", str(frame.mark)))
        extreme = (max if long else min)(frame.mark, extreme)
        trade.plan = {**plan, "extreme": number(extreme)}
        delta = extreme * Decimal(plan["trail_pct"]) / 100
        if (frame.mark <= extreme - delta if long else frame.mark >= extreme + delta):
            return "TRAILING"
    return None


def _trailing(trade: Trade, until: int) -> int | None:
    """Scan only up to the first competing event, without looking past the trigger."""
    pair = PAIRS[trade.symbol]
    plan = trade.plan
    extreme = int(Decimal(plan["extreme"]) / pair.price_step)
    long = trade.side != "SHORT"
    # Integer ticks and millionths of one percent. Keep exact equality at the boundary.
    rate = int(Decimal(plan["trail_pct"]) * 1_000_000)
    for ts, prices, _ in market._slices(pair, trade.checked_at + TICK, until):
        op = np.maximum if long else np.minimum
        water = op(op.accumulate(prices), extreme)
        hits = np.abs(water - prices) * 100_000_000 >= water * rate
        if hits.any():
            index = int(hits.argmax())
            trade.plan = {**plan, "extreme": number(pair.price(water[index]))}
            return ts + index * TICK
        extreme = int(water[-1])
    trade.plan = {**plan, "extreme": number(pair.price(extreme))}
    return None


def synthetic_event(trade: Trade, now: int) -> tuple[int, str] | None:
    pair = PAIRS[trade.symbol]
    plan = trade.plan or {}
    after = trade.checked_at
    if after >= now:
        return None
    if trade.product == "options":
        return (trade.expires_at, "EXPIRED") if trade.expires_at <= now else None
    if plan.get("exit"):
        # Closed sessions carry Friday's already consumed book. Scheduling
        # every clock tick cannot uncover any new depth.
        due = pair.open_tick(after + TICK, now)
        if due is None:
            return None
        if trade.product == "futures":
            reason = _perpetual_event(trade, due, market.price_at(pair, due))
            if reason:
                return due, reason
        return due, plan["exit"]
    candidate = None
    if trade.status == "PENDING" and plan.get("oco_limit"):
        buy = trade.side == "BUY"
        adjustment = pair.price(pair.spread_ticks) * (-1 if buy else 1)
        limit = market.first_crossing(pair, after, now, trade.limit_price + adjustment, below=buy)
        if plan.get("oco_leg"):
            return (limit, "MATCH") if limit else None
        stop = market.first_crossing(pair, after, limit or now,
                                     Decimal(plan["stop_price"]) + adjustment, below=not buy)
        if stop:
            return stop, "OCO_STOP"
        return (limit, "OCO_LIMIT") if limit else None
    if trade.status == "PENDING" and not plan.get("oco"):
        due = advanced.next_release(trade, now)
        release = (due, "SLICE") if due else None
        if "visible_quantity" in plan and not Decimal(plan["visible_quantity"]):
            return release
        buy = trade.side in ("BUY", "LONG")
        stop = plan.get("stop_price") and not plan.get("triggered_at")
        price = Decimal(plan["stop_price"]) if stop else trade.limit_price
        if price is None:
            when = pair.open_tick(after + TICK, now)
            return (when, "MATCH") if when is not None else release
        edge = price + pair.price(pair.spread_ticks) * (-1 if buy else 1)
        when = market.first_crossing(pair, after, due or now, edge, below=not buy if stop else buy)
        return (when, "TRIGGER" if stop else "MATCH") if when else release

    long = trade.side != "SHORT"
    funding = plan.get("next_funding")
    if funding and funding <= now:
        # Weekday products do not fund while closed.
        while funding <= now and not pair.is_open(funding):
            funding += FUNDING_INTERVAL
        if funding <= now:
            candidate = funding, "FUNDING"
    thresholds = []
    if trade.product == "futures":
        thresholds.append((threshold(trade), long, "LIQUIDATED"))
    for key, below, reason in (("stop_loss", long, "STOP_LOSS"), ("take_profit", not long, "TAKE_PROFIT")):
        if plan.get(key):
            thresholds.append((Decimal(plan[key]), below, reason))
    for edge, below, reason in thresholds:
        if edge is None:
            continue
        when = market.first_crossing(pair, after, candidate[0] if candidate else now, edge, below=below)
        if when and (not candidate or when < candidate[0] or reason == "LIQUIDATED"):
            candidate = when, reason
    if plan.get("trail_pct"):
        when = _trailing(trade, candidate[0] if candidate else now)
        if when and (not candidate or when < candidate[0]):
            candidate = when, "TRAILING"
    return candidate
