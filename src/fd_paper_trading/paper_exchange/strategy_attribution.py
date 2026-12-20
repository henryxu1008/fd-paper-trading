"""Read-only attribution by release, immutable wallet sequence and scoped remote order."""
from collections import defaultdict
from decimal import Decimal, localcontext

from sqlalchemy import BigInteger, func, select, tuple_

from .matching import COPY_FILLS, PRICE_STEP
from .models import Entry
from .quant_models import Decision
from .rules import ZERO, number
from .strategy_decisions import slippage
from .venue_accounts import VenueEvent
from .venue_control import Plan, VenueOrder

PAGE = 12


def _compare(order, fills, paper, duplicate):
    output = dict(request_id=order.request_id, status=order.status, matched=False, price=None, quantity=None,
                  no_fill=order.status in ("rejected", "canceled") and not fills and not Decimal(order.filled or 0),
                  slippage_bps=None, quantity_gap=None, fees={}, delay_seconds=order.created_at - paper["sample"])
    # Limit prices and missing reports are not executions. Refuse ambiguous
    # native identifiers, wrong sides and fills without full quantity evidence.
    if not fills or duplicate or paper["side"] != order.fields["side"] or not paper["price"]:
        return output
    with localcontext() as ctx:
        ctx.prec = 110
        qty = total = ZERO
        fees = defaultdict(Decimal)
        for fill in fills:
            if (fill["side"] != paper["side"] or not Decimal(fill.get("quantity") or 0)
                    or not Decimal(fill.get("price") or 0)):
                return output
            size = Decimal(fill["quantity"])
            total += Decimal(fill["quote"]) if fill.get("quote") else size * Decimal(fill["price"])
            qty += size
            if fill.get("fee") is not None and fill.get("fee_asset"):
                fees[fill["fee_asset"]] += Decimal(fill["fee"])
        if qty != Decimal(order.filled or 0) or qty > Decimal(order.fields["quantity"]) or total <= 0:
            return output
        signed = qty if paper["side"] == "BUY" else -qty
        avg = total / qty
        output.update(matched=True, price=number(avg.quantize(PRICE_STEP)),
                      quantity=number(signed), quantity_gap=number(signed - Decimal(paper["quantity"])),
                      slippage_bps=slippage(avg, paper["price"], paper["side"]),
                      fees={key: number(value) for key, value in fees.items()})
    return output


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
    orders = (await db.execute(select(o, Entry.detail).join(Plan, Plan.id == o.plan_id).join(
        Entry, (Entry.user_id == o.owner) & (Entry.sequence == seq),
    ).where(
        o.owner == plan.user_id, Plan.owner == plan.user_id, Plan.source_id == plan.id, Plan.binding == o.binding,
        o.fields["product"].astext == "spot", o.fields["symbol"].astext == plan.symbol,
        Entry.kind.in_(COPY_FILLS), Entry.detail["reason"].astext == "SIGNAL",
        Entry.detail["copy_id"].astext == str(plan.id), Entry.detail["strategy_release"].astext == release,
        tuple_(release, Entry.detail["signal_at"].astext).in_(list(expected)),
    ).order_by(o.created_at.desc(), o.request_id))).all()
    keys = {(r.binding, r.venue_order_id) for r, _ in orders if r.venue_order_id}
    fills, duplicate = defaultdict(list), set()
    if keys:
        duplicates = await db.execute(select(o.binding, o.venue_order_id).where(
            o.owner == plan.user_id, o.fields["product"].astext == "spot", o.fields["symbol"].astext == plan.symbol,
            tuple_(o.binding, o.venue_order_id).in_(keys),
        ).group_by(o.binding, o.venue_order_id).having(func.count() > 1))
        duplicate.update(duplicates.tuples())
        records = await db.execute(select(VenueEvent.binding, d).where(
            VenueEvent.user_id == plan.user_id, d["kind"].astext == "fill",
            d["product"].astext == "spot", d["symbol"].astext == plan.symbol,
            tuple_(VenueEvent.binding, d["order_id"].astext).in_(keys),
        ))
        for binding, fill in records:
            fills[binding, fill["order_id"]].append(fill)
    for order, leg in orders:
        k = (order.binding, order.venue_order_id)
        row = expected[order.routing["source_release"], str(leg["signal_at"])]
        signed = Decimal(leg["quantity"]) * (1 if leg["side"] == "BUY" else -1)
        paper = dict(side=leg["side"], price=leg["price"], quantity=number(signed), sample=leg["sample"])
        results[row.sequence].append(_compare(order, fills[k], paper, k in duplicate))
    return results


async def observations(db, plan, before=None):
    # Keyset page by closed candle, keeping the shadow and paper pair together.
    ends = select(Decision.bar_end).where(Decision.plan_id == plan.id)
    if before is not None:
        ends = ends.where(Decision.bar_end < before)
    times = list(await db.scalars(ends.distinct().order_by(Decision.bar_end.desc()).limit(PAGE + 1)))
    columns = (Decision.bar_end, Decision.release, Decision.version, Decision.shadow,
               Decision.digest, Decision.sequence, Decision.result, Decision.inputs["source"].astext.label("source"))
    rows = (await db.execute(select(*columns).where(
        Decision.plan_id == plan.id, Decision.bar_end.in_(times[:PAGE]),
    ).order_by(Decision.bar_end.desc(), Decision.shadow, Decision.release))).all()
    live = await _orders(db, plan, rows)
    return dict(observations=[dict(version=r.version, bar_end=r.bar_end, release=r.release, shadow=r.shadow,
                                   digest=r.digest, source=r.source, **r.result,
                                   live=[] if r.shadow else live[r.sequence]) for r in rows],
                before=times[PAGE - 1] if len(times) > PAGE else None)
