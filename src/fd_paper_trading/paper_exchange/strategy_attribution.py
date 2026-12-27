"""Read-only attribution by release, immutable wallet sequence and scoped remote order."""
from collections import defaultdict
from decimal import Decimal, localcontext

from sqlalchemy import BigInteger, String, cast, select, tuple_

from . import order_index
from .ledger_facts import COPY_FILLS, PRICE_STEP
from .models import Entry
from .quant_models import Decision
from .rules import ZERO, number
from .execution_quality import elapsed, slippage, trusted_execution, verified_fills
from .venue_accounts import VenueEvent
from .venue_control import Plan, VenueOrder

PAGE = 12


def _compare(order, fills, paper, trusted):
    output = dict(request_id=order.request_id, status=order.status, matched=False, price=None, quantity=None,
                  no_fill=trusted and order.status in ("rejected", "canceled") and not fills
                  and order.filled is not None and Decimal(order.filled) == ZERO,
                  slippage_bps=None, quantity_gap=None, fees={}, delay_seconds=elapsed(paper["sample"], order.created_at))
    if not trusted or paper["side"] != order.fields["side"] or not paper["price"]:
        return output
    verified = verified_fills(fills, paper["side"], order.fields["quantity"], order.filled)
    if not verified:
        return output
    avg, qty, fees = verified
    with localcontext() as ctx:
        ctx.prec = 110
        signed = qty if paper["side"] == "BUY" else -qty
        output.update(matched=True, price=number(avg.quantize(PRICE_STEP)),
                      quantity=number(signed), quantity_gap=number(signed - Decimal(paper["quantity"])),
                      slippage_bps=slippage(avg, paper["price"], paper["side"]), fees=fees)
    return output


def _quality(row, funded):
    trial = row.result
    metrics = dict(signal_seconds=elapsed(row.bar_end, trial.get("sample")),
                   shadow_gap_bps=None, shadow_quantity_gap=None)
    if not row.shadow or len(funded) != 1:
        return metrics
    base = funded[0]
    paper = base.result
    # The releases can differ. Require the same market observation, order
    # direction and requested size. Never compare a pending exit to a full one.
    if (not row.source or row.source != base.source or not row.candle or row.candle != base.candle
            or not trial.get("signal") or not trial.get("close")
            or any(trial.get(k) != paper.get(k) for k in ("signal", "close", "side"))
            or any(r.get("outcome") != "filled" or not r.get("price") or not r.get("quantity")
                   for r in (trial, paper))):
        return metrics
    with localcontext() as ctx:
        ctx.prec = 110
        gap = slippage(trial["price"], paper["price"], trial.get("side"))
        if gap is not None:
            metrics.update(shadow_gap_bps=gap,
                           shadow_quantity_gap=number(Decimal(trial["quantity"]) - Decimal(paper["quantity"])))
    return metrics


async def _orders(db, plan, rows):
    results = defaultdict(list)
    expected = {(str(r.release), str(r.bar_end)): r for r in rows if not r.shadow and r.sequence is not None}
    if not expected:
        return results
    o, d = VenueOrder, VenueEvent.data
    # One decision may exit in several ledger entries. Join each delegated
    # order to its exact fill, even if the plan has since changed release.
    seq = o.routing["signal_sequence"].astext.cast(BigInteger)
    release = o.routing["source_release"].astext
    projection = order_index.delegated(plan.user_id)
    r = projection.c
    orders = (await db.execute(select(o, Entry.detail, *r).select_from(o).join(
        projection, r.reference == cast(o.request_id, String),
    ).join(Plan, Plan.id == o.plan_id).join(
        Entry, (Entry.user_id == o.owner) & (Entry.sequence == seq),
    ).where(
        o.owner == plan.user_id, Plan.owner == plan.user_id, Plan.source_id == plan.id, Plan.binding == o.binding,
        o.fields["product"].astext == "spot", o.fields["symbol"].astext == plan.symbol,
        Entry.kind.in_(COPY_FILLS), Entry.detail["reason"].astext == "SIGNAL",
        Entry.detail["copy_id"].astext == str(plan.id), Entry.detail["strategy_release"].astext == release,
        tuple_(release, Entry.detail["signal_at"].astext).in_(list(expected)),
    ).order_by(o.created_at.desc(), o.request_id))).all()
    keys = {(row.binding, row.venue_order_id) for row in orders if row.venue_order_id and not row.ambiguous}
    fills = defaultdict(list)
    if keys:
        records = await db.execute(select(VenueEvent.binding, d).where(
            VenueEvent.user_id == plan.user_id, d["kind"].astext == "fill",
            d["product"].astext == "spot", d["symbol"].astext == plan.symbol,
            tuple_(VenueEvent.binding, d["order_id"].astext).in_(keys),
        ))
        for binding, fill in records:
            fills[binding, fill["order_id"]].append(fill)
    for projected in orders:
        order, leg = projected[:2]
        k = (projected.binding, projected.venue_order_id)
        row = expected[order.routing["source_release"], str(leg["signal_at"])]
        signed = Decimal(leg["quantity"]) * (1 if leg["side"] == "BUY" else -1)
        paper = dict(side=leg["side"], price=leg["price"], quantity=number(signed), sample=leg.get("sample"))
        trusted = not projected.opening_unitemized and trusted_execution(projected, order.links().get("pending"))
        results[row.sequence].append(_compare(order, fills[k], paper, trusted))
    return results


async def observations(db, plan, before=None):
    # Keyset page by closed candle, keeping the shadow and paper pair together.
    ends = select(Decision.bar_end).where(Decision.plan_id == plan.id)
    if before is not None:
        ends = ends.where(Decision.bar_end < before)
    times = list(await db.scalars(ends.distinct().order_by(Decision.bar_end.desc()).limit(PAGE + 1)))
    columns = (Decision.bar_end, Decision.release, Decision.version, Decision.shadow,
               Decision.digest, Decision.sequence, Decision.result, Decision.inputs["bars"][-1].label("candle"),
               Decision.inputs["source"].astext.label("source"))
    rows = (await db.execute(select(*columns).where(
        Decision.plan_id == plan.id, Decision.bar_end.in_(times[:PAGE]),
    ).order_by(Decision.bar_end.desc(), Decision.shadow, Decision.release))).all()
    funded = defaultdict(list)
    for row in rows:
        if not row.shadow:
            funded[row.bar_end].append(row)
    live = await _orders(db, plan, rows)
    return dict(observations=[dict(version=r.version, bar_end=r.bar_end, release=r.release, shadow=r.shadow,
                                   digest=r.digest, source=r.source, **r.result,
                                   quality=_quality(r, funded[r.bar_end]),
                                   live=[] if r.shadow else live[r.sequence]) for r in rows],
                before=times[PAGE - 1] if len(times) > PAGE else None)
