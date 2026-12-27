"""Frozen strategy inputs shared by paper, shadow and exact signal replay.

This module has no session for remote execution. A shadow can only change its
own scratch balances and observations. It cannot create a wallet Entry.
"""
import asyncio
import hashlib
import json
from decimal import Decimal, localcontext
from uuid import UUID

from ..api.errors import APIError
from ..marketdata.provider import Bar
from ..strategy.spec import TemplateSpec
from . import plan_diagnostics, strategies
from .catalogue import PAIRS
from .leaders import STEP, completed_bars, replay_score
from .matching import PRICE_STEP, fill_facts, settle_spot, template_buy, walk
from .models import CopyPlan, Wallet
from .quant_models import Decision, Version
from .rules import ZERO, number
from .tape import close_wait

ENGINE = "template-4h-v1"
FUNDS = ("cash", "quantity", "avg_price", "cost_basis", "realized_pnl", "fees")


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def release(plan):
    if strategies.origin(plan) == "strategy":
        return UUID(plan.spec["release"]) if plan.spec.get("release") else plan.id
    return None


def definition(plan, program=None):
    program = program or plan.spec
    return dict(symbol=plan.symbol, template=program["template"], params=program["params"],
                budget=number(plan.budget.quantize(Decimal("0.00000001"))), engine=ENGINE)


def version(plan, when, n=1, program=None):
    spec = definition(plan, program)
    return Version(plan_id=plan.id, number=n, definition=spec, digest=fingerprint(spec), created_at=when)


async def approved_definition(db, plan, *, initialize=False):
    """Do not let a copied or stale execution spec borrow a release's consent."""
    if strategies.origin(plan) != "strategy":
        return True
    if not {"template", "params"}.issubset(plan.spec):
        return False
    n = plan.spec.get("version", 1)
    row = await db.get(Version, (plan.id, n), populate_existing=True)
    if row is None:
        # A legacy plan may be materialized under the owner and wallet
        # locks only when a user explicitly reviews the first grant.
        if not initialize or n != 1 or plan.spec.get("release"):
            return False
        db.add(version(plan, plan.started_at))
        return True
    return row.digest == fingerprint(row.definition) == fingerprint(definition(plan))


def _spec(data):
    return TemplateSpec(kind="template", symbol=data["symbol"], template=data["template"], params=data["params"])


def _calculate(inputs):
    program = inputs["program"]
    if program["engine"] != ENGINE:
        raise APIError("strategy_version", "The stored evaluator is not available", 409)
    spec = _spec(program)
    bars = tuple(Bar(t, *(Decimal(x) for x in values)) for t, *values in inputs["bars"])
    delta = strategies.signal(spec, bars, Decimal(inputs["quantity"]), Decimal(inputs["cash"]))
    # A rolling backtest has its own inventory. Do not use its final position as the funded signal.
    replay = asyncio.run(replay_score(spec, bars, Decimal(program["budget"])))
    return dict(signal=number(delta), close=number(bars[-1].close), backtest_qty=replay["delta"])


async def decide(tape, plan, end, *, shadow=False):
    program = definition(plan)
    bars = await completed_bars(tape, _spec(program), end)
    if not bars:
        return None
    rows = [[b.ts, number(b.open), number(b.high), number(b.low), number(b.close), number(b.volume)] for b in bars]
    inputs = dict(program=program, cash=number(plan.cash), quantity=number(plan.quantity),
                  source=tape.name, end=end, bars=rows)
    result = await asyncio.to_thread(_calculate, inputs)
    return Decision(plan_id=plan.id, release=release(plan), bar_end=end, version=plan.spec.get("version", 1),
                    shadow=shadow, inputs=inputs, digest=fingerprint(inputs), result=result)


async def replay(inputs, expected, digest):
    if fingerprint(inputs) != digest:
        raise APIError("strategy_version", "Stored observation integrity check failed", 409)
    actual = await asyncio.to_thread(_calculate, inputs)
    return dict(matched=all(expected[k] == value for k, value in actual.items()), **actual,
                digest=digest, bars=len(inputs["bars"]), end=inputs["end"], source=inputs["source"])


def slippage(price, benchmark, side):
    if price is None or not benchmark or not side:
        return None
    with localcontext() as ctx:
        ctx.prec = 80
        factor = 10000 if side == "BUY" else -10000
        return number(((Decimal(price) / Decimal(benchmark) - 1) * factor).quantize(Decimal("0.0001")))


def finish(decision, frame, *, facts=None, fee=None, reason=None, pending=False):
    """Attribute later sell legs to the same frozen decision without averaging rounded prices."""
    result = decision.result
    if not facts and "sample" in result:
        return
    side = price = None
    qty = gross = ZERO
    outcome = reason or "hold"
    if facts:
        side = facts["side"]
        with localcontext() as ctx:
            ctx.prec = 80
            qty = Decimal(result.get("quantity", 0)) + Decimal(facts["quantity"]) * (1 if side == "BUY" else -1)
            gross = Decimal(result.get("executed_quote", 0)) + sum(
                Decimal(f["price"]) * Decimal(f["quantity"]) for f in facts["fills"])
            price = number((gross / abs(qty)).quantize(PRICE_STEP))
            fee = Decimal(result.get("fee") or 0) + fee
        outcome = "partial" if pending else "filled"
    decision.result = dict(result, sample=result.get("sample", frame.at), side=side, price=price, quantity=number(qty),
                           fee=number(fee), executed_quote=number(gross), outcome=outcome,
                           slippage_bps=slippage(price, result["close"], side),
                           quantity_gap=number(qty - Decimal(result["backtest_qty"])))


async def continue_exit(db, plan, frame, entry):
    decision = await db.get(Decision, (plan.id, release(plan), plan.last_bar))
    # A plan restored mid-exit may lack a matching open sell. Never net a
    # sale against a buy just because the release and cursor coincide.
    if not decision or decision.shadow or decision.result.get("outcome") not in ("NO_DEPTH", "partial"):
        return
    if decision.result.get("side") not in (None, "SELL") or Decimal(decision.result["signal"]) >= ZERO:
        return
    decision.sequence = decision.sequence or entry.sequence
    finish(decision, frame, facts=entry.detail, fee=entry.fee, pending=bool(plan.quantity))


def balances(plan):
    return {k: number(getattr(plan, k)) for k in FUNDS}


def end_shadow(plan):
    if plan.spec and "shadow" in plan.spec:
        plan.spec = {k: v for k, v in plan.spec.items() if k != "shadow"}


async def advance_shadow(exchange, wallet, source, end, frame, *, now, starting=False):
    shadow = source.spec.get("shadow")
    if not shadow or (not shadow.get("selling") and shadow["last_bar"] >= end):
        return
    # An outstanding sell belongs to its original decision, even if a new
    # candle has closed while waiting for depth.
    boundary = shadow["last_bar"] if shadow.get("selling") else end
    context = dict(shadow=True, frame=frame, bar_end=boundary)
    if reason := close_wait(frame, boundary):
        if starting:
            raise APIError("feed_stale", "Waiting for depth after the candle close", 409)
        if shadow.get("next_at", 0) <= now:
            plan_diagnostics.note(source, now, "waiting", reason, **context)
        return
    if frame.at < shadow.get("next_at", 0):
        return
    prior = None
    if shadow.get("selling"):
        key = (source.id, UUID(shadow["program"]["release"]), shadow["last_bar"])
        prior = await exchange.session.get(Decision, key)
        if not prior or not prior.shadow:
            source.spec = {**source.spec, "shadow": dict(shadow, missed_at=end)}
            plan_diagnostics.note(source, now, "blocked", "SHADOW_MISSING", **context)
            return
    failure = "CANDLES_MISSING"
    try:
        sample = await _shadow_sample(exchange.tape, wallet, source, end, frame, shadow, prior)
    except Exception as exc:
        # Isolate only the trial calculation. Database writes and task
        # cancellations must still propagate to the caller's transaction.
        if starting:
            raise APIError("strategy_version", "Cannot evaluate this shadow", 409) from exc
        failure = "SHADOW_FAILED"
        sample = None
    if sample is None:
        if starting:
            raise APIError("feed_stale", "Waiting for completed candles", 409)
        retry = frame.at + 1 if prior else end + STEP
        source.spec = {**source.spec, "shadow": dict(shadow, missed_at=end, next_at=retry)}
        plan_diagnostics.note(source, now, "blocked", failure, **context)
        return
    decision, state, event = sample
    plan_diagnostics.note(source, now, **event, **context)
    # A slow exit may consume the first quote of a newer bar. Evaluate
    # that bar independently on the next fresh sample, even if paper is idle.
    state["next_at"] = frame.at + 1 if state["selling"] else max(frame.at + 1, decision.bar_end + STEP)
    exchange.session.add(decision)
    source.spec = {**source.spec, "shadow": dict(program=shadow["program"], last_bar=decision.bar_end, **state)}


async def _shadow_sample(tape, wallet, source, end, frame, shadow, prior):
    # Use a transient plan and copy-on-write depth. Matching can neither consume
    # the funded wallet's book nor transfer personal inventory to the candidate.
    balances_in = {k: Decimal(shadow[k]) for k in FUNDS}
    plan = CopyPlan(id=source.id, symbol=source.symbol, budget=source.budget,
                    spec=dict(origin="strategy", **shadow["program"]), **balances_in)
    decision = prior or await decide(tape, plan, end, shadow=True)
    if not decision:
        return
    size = Decimal(decision.result["signal"])
    book = Wallet(liquidity=wallet.liquidity)
    fill = reason = None
    if size > 0 and (not plan.quantity or plan.spec["template"] == "dca"):
        fill, reason = template_buy(book, frame, size, plan.cash)
    elif size < 0 and plan.quantity:
        fill = walk(book, frame, False, plan.quantity)
        if not fill.filled_quantity:
            fill, reason = None, "NO_DEPTH"
    facts = fee = None
    event = dict(status="hold", reason="NO_SIGNAL", signal=decision.result["signal"])
    if fill:
        side = "BUY" if size > 0 else "SELL"
        facts = dict(fill_facts(fill), side=side)
        change, fee, _ = settle_spot(plan, PAIRS[plan.symbol], side, facts)
        plan.cash += change
        plan.fees += fee
        # Attribute only this leg. Decision.result can aggregate earlier legs.
        event.update(status="partial" if size < 0 and plan.quantity else "filled", reason="SIGNAL",
                     side=side, quantity=facts["quantity"], cash_change=number(change), fee=number(fee))
    elif reason:
        event.update(status="waiting" if size < 0 else "blocked", reason=reason,
                     side="BUY" if size > 0 else "SELL")
    state = dict(selling=size < 0 and bool(plan.quantity), **balances(plan))
    finish(decision, frame, facts=facts, fee=fee, reason=reason, pending=state["selling"])
    return decision, state, event
