"""Read-only attribution by release, immutable wallet sequence and scoped remote order."""
from collections import defaultdict
from decimal import Decimal, localcontext

from sqlalchemy import Numeric, String, case, cast, func, literal, select, tuple_, union_all

from . import order_index
from .ledger_facts import CASH_PATTERN, COPY_FILLS, PRICE_STEP
from .models import Entry
from .quant_models import Decision, Version, VersionAction
from .rules import ZERO, number
from .execution_quality import elapsed, slippage, trusted_execution, verified_fills
from .venue_snapshots import VenueEvent
from .venue_models import Plan, VenueOrder

PAGE = 12


def _activations(plan):
    # The initial release is the plan id. Every promotion and rollback creates
    # a distinct release. A candidate or a shadow is never a funded release.
    initial = select(cast(Version.plan_id, String).label("release"), Version.number).where(
        Version.plan_id == plan.id, Version.number == 1,
    )
    action = VersionAction
    changed = select(action.result["release"].astext, Version.number).join_from(
        action, Version, (Version.plan_id == action.plan_id)
        & (cast(Version.number, String) == action.result["version"].astext),
    ).where(action.owner == plan.user_id, action.plan_id == plan.id, action.kind.in_(("promote", "rollback")))
    return initial.union(changed).subquery()


def _paper_fills(plan):
    # Keep the JSON key constant even on generic prepared plans so PostgreSQL
    # can use the (user_id, detail->>'copy_id', sequence) expression index.
    d = Entry.detail
    plan_id = d[literal("copy_id", literal_execute=True)].astext
    return (
        Entry.user_id == plan.user_id, Entry.kind.in_(COPY_FILLS), Entry.trade_id.is_(None),
        plan_id == str(plan.id), d["symbol"].astext == plan.symbol,
        d["origin"].astext == "strategy", d["product"].astext == "spot",
    )


def _receipts(plan, as_of, *, after=None, at=None):
    # Decision.sequence alone misses manual stops, protective liquidations
    # and later partial exits. The wallet ledger records each actual fill.
    activations = _activations(plan)
    active = activations.c
    d = Entry.detail
    raw = d["realized_pnl"].astext
    pnl = case((raw.regexp_match(CASH_PATTERN), cast(raw, Numeric)))
    scope = [active.release, active.number]

    def total(value):
        # PostgreSQL SUM skips NULL. Withhold an incomplete total instead.
        complete = func.bool_and(value.is_not(None)).over(partition_by=scope)
        return case((complete, func.sum(value).over(partition_by=scope)))

    # The sale already includes the proportional, fee-inclusive entry basis,
    # even when it was acquired before a promotion. Never deduct fees twice.
    realized = case((Entry.kind == "COPY_BUY", ZERO), else_=pnl)
    query = select(
        Entry.sequence, Entry.fee, Entry.kind, Entry.occurred_at,
        active.release, active.number, d["price"].astext.label("price"), d["quantity"].astext.label("quantity"),
        d["source"].astext.label("source"), d["reason"].astext.label("reason"), d["signal_at"].label("signal_at"),
        pnl.label("pnl"), func.count().over(partition_by=scope).label("fills"),
        total(realized).label("realized"), total(Entry.fee).label("fees"),
        func.max(Entry.sequence).over().label("as_of"),
    ).select_from(Entry).outerjoin(
        activations, (active.release == d["strategy_release"].astext)
        & (cast(active.number, String) == d["strategy_version"].astext),
    ).where(*_paper_fills(plan))
    if as_of is not None:
        query = query.where(Entry.sequence <= as_of)
    if after is not None:
        query = query.where(Entry.sequence > after)
    if at is not None:
        query = query.where(Entry.occurred_at <= at)
    return query.subquery()


async def current_totals(view, plans, after, as_of):
    """One aggregate row per selected release, including releases with no fills.

    Use the same verified receipts and fee-inclusive P&L as the detail page.
    A missing activation or unassigned fill is not evidence for zero returns.
    """
    queries = []
    for plan in plans:
        if plan.user_id != view.user_id:
            raise ValueError("Unexpected strategy owner")
        version = plan.spec.get("version", 1)
        release = plan.spec.get("release", str(plan.id))
        activations = _activations(plan).c
        verified = select(activations.release).where(
            activations.release == release, activations.number == version,
        ).exists()
        row = _receipts(plan, as_of, after=after, at=view.at).c
        current = (row.release == release) & (row.number == version)
        # The window totals repeat on each fill. Select one copy of each
        # rather than summing across fills or reading every evidence page.
        queries.append(select(
            literal(plan.id, type_=Version.plan_id.type).label("plan_id"), verified.label("verified"),
            func.count().filter(row.release.is_(None)).label("unassigned"),
            func.max(row.sequence).filter(current).label("sequence"),
            func.count().filter(current).label("fills"),
            func.count().filter(current & (row.kind == "COPY_SELL")).label("closed"),
            func.max(row.realized).filter(current).label("realized"),
            func.max(row.fees).filter(current).label("fees"),
        ))
    return {r.plan_id: r for r in await view.session.execute(union_all(*queries))} if queries else {}


async def performance(db, plan, before=None, as_of=None):
    # Page after aggregation so each displayed release always has complete
    # totals at the same ledger watermark as its itemized receipts.
    receipts = _receipts(plan, as_of)
    seq = receipts.c.sequence
    query = select(receipts).order_by(seq.desc()).limit(PAGE + 1)
    if before is not None:
        query = query.where(seq < before)
    records = (await db.execute(query)).all()
    releases, rows = {}, []
    for r in records[:PAGE]:
        identity = dict(version=r.number, release=r.release, verified=r.release is not None)
        releases[r.release] = dict(**identity, fills=r.fills, realized_pnl=number(r.realized), fees=number(r.fees))
        buy = r.kind == "COPY_BUY"
        rows.append(dict(**identity, sequence=r.sequence, order_id=f"copy-{r.sequence}", time=r.occurred_at,
                         side="BUY" if buy else "SELL", price=r.price, quantity=r.quantity,
                         realized_pnl=None if buy else number(r.pnl), fee=number(r.fee), source=r.source,
                         signal_at=r.signal_at if r.reason == "SIGNAL" else None))
    return dict(plan_id=plan.id, symbol=plan.symbol, releases=list(releases.values()), rows=rows,
                before=records[PAGE - 1].sequence if len(records) > PAGE else None,
                as_of=records[0].as_of if records else as_of or 0)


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
    expected = {(str(r.release), str(r.bar_end), r.result["side"]): r for r in rows
                if not r.shadow and r.sequence is not None and r.result.get("side") in ("BUY", "SELL")}
    if not expected:
        return results
    o, d = VenueOrder, VenueEvent.data
    # One decision may exit in several ledger entries. Join each delegated
    # order to its exact fill, even if the plan has since changed release.
    # Match order_evidence's integer-only routing rule. Compare the canonical
    # ledger id as text so even an oversized legacy number cannot fail a page.
    seq = o.routing["signal_sequence"]
    side = o.fields["side"].astext
    release = o.routing["source_release"].astext
    projection = order_index.delegated(plan.user_id)
    r = projection.c
    orders = (await db.execute(select(o, Entry.detail, *r).select_from(o).join(
        projection, r.reference == cast(o.request_id, String),
    ).join(Plan, Plan.id == o.plan_id).join(
        Entry, (Entry.user_id == o.owner) & (cast(Entry.sequence, String) == seq.astext),
    ).where(
        o.owner == plan.user_id, Plan.owner == plan.user_id, Plan.source_id == plan.id, Plan.binding == o.binding,
        Plan.kind == "strategy", Plan.symbol == plan.symbol, func.jsonb_typeof(seq) == "number",
        o.fields["product"].astext == "spot", o.fields["symbol"].astext == plan.symbol,
        *_paper_fills(plan), Entry.detail["reason"].astext == "SIGNAL",
        Entry.detail["strategy_release"].astext == release,
        Entry.kind == "COPY_" + side, Entry.detail["side"].astext == side,
        tuple_(release, Entry.detail["signal_at"].astext, side).in_(list(expected)),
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
        row = expected[order.routing["source_release"], str(leg["signal_at"]), leg["side"]]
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
