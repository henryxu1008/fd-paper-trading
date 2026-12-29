"""Bounded, owner-scoped projections for the simulation assistant.

Order records use the same grouping, fill calculations and frozen benchmarks
as the order center. No account directory or exchange adapter is consulted.
"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import String, cast, func, literal, select
from sqlalchemy.orm import lazyload

from . import assistant_research as research, execution_quality, order_evidence, plan_diagnostics, review, strategy_attribution
from .catalogue import DAY, PAIRS
from .ledger_facts import number
from .models import CopyPlan, Entry, Wallet
from .quant_models import VersionAction
from .strategy_parameters import PARAM_LIMITS

DISPLAY = 5
ADVERSE_BPS = Decimal("10")
FLAGS = ("liquidated", "partial", "adverse")


def fact(key, value, unit=""):
    return dict(key=key, value=number(value) if isinstance(value, Decimal) else str(value), unit=unit)


def cite(source, at, *, start=None, provider=None):
    return dict(source=source, at=at, provider=provider, start=start)


def _round(owner, through):
    # Reset and order commands may share one clock tick. Match the immutable
    # sequence boundary used in review, including for exact references.
    last = select(func.max(Entry.sequence)).where(
        Entry.user_id == owner, Entry.kind == "RESET", Entry.sequence <= through,
    )
    return func.coalesce(last.correlate(None).scalar_subquery(), 0)


async def future_inventory(view, wallet):
    future = select(Entry.sequence).where(
        Entry.user_id == view.user_id, Entry.sequence <= wallet.sequence, Entry.occurred_at > view.at,
    )
    return await view.session.scalar(select(future.exists()))


def _order_record(item):
    local = item.local
    quality = execution_quality.paper(local, item.close)
    pair = PAIRS[local["symbol"]]
    status = local["status"]
    metrics = [fact("quantity", local["quantity"], pair.base), fact("filled", local["filled"], pair.base)]
    for key, value, unit in (
        ("fill_pct", quality["fill_pct"], "%"), ("price", quality["average_price"], pair.quote),
        ("benchmark_price", quality["benchmark_price"], pair.quote), ("slippage_bps", quality["slippage_bps"], "bp"),
        ("fees", local["fee"], "USDT"), ("realized_pnl", local["realized_pnl"], "USDT"),
    ):
        if value is not None:
            metrics.append(fact(key, value, unit))
    filled = Decimal(local["filled"])
    missing = filled > 0 and quality["slippage_bps"] is None
    if status == "LIQUIDATED" or any(e["kind"] == "LIQUIDATED" or e.get("reason") == "LIQUIDATED"
                                     for e in local["entries"]):
        reason = "liquidated"
    elif status == "PARTIAL" or 0 < filled < Decimal(local["quantity"]):
        reason = "partial"
    elif quality["slippage_bps"] is not None and Decimal(quality["slippage_bps"]) >= ADVERSE_BPS:
        reason = "adverse"
    elif missing:
        reason = "missing_price"
    else:
        reason = {"PENDING": "pending", "CANCELLED": "cancelled"}.get(status, "settled")
    return dict(kind="order", reference=local["id"], at=local["updated_at"], reason=reason, facts=metrics,
                status=status, symbol=local["symbol"], side=local["side"], product=local["product"],
                benchmark=quality["benchmark"]), missing


async def orders(view, answer, window, order_id):
    findings, facts = answer["findings"], answer["facts"]
    start, end = window
    wallet = await view.session.get(Wallet, view.user_id)
    if wallet and wallet.reset_at > start:
        if not order_id:
            findings.append("reset_window")
        start = wallet.reset_at
    answer["citations"].append(cite("orders", end - 1, start=min(start, end - 1) if not order_id else None))
    if not wallet or start >= end:
        findings.append("no_orders")
        return
    # Group first, then apply the last-update window. A prior-day order with
    # later fills cannot be represented as if those fills had not happened.
    links = review.order_links(view, Entry.occurred_at, symbol=answer["symbol"], product=None, source=None,
                               order_id=order_id).cte()
    updated = func.max(links.c.occurred_at)
    query = select(literal("paper").label("origin"), links.c.order_id.label("reference")).group_by(
        links.c.order_id,
    ).having(func.min(links.c.sequence) > _round(view.user_id, wallet.sequence),
             func.max(links.c.sequence) <= wallet.sequence,
             updated >= start, updated < end).order_by(updated.desc(), func.max(links.c.sequence).desc())
    rows = (await view.session.execute(query.limit(review.PAGE_SIZE + 1))).all()
    if not rows:
        findings.append("no_orders")
        return
    sample = rows[:review.PAGE_SIZE]
    evidence = await order_evidence.load(view, sample)
    records = []
    missing = 0
    for row in sample:
        card, gap = _order_record(evidence["paper", row.reference])
        records.append(card)
        missing += gap
    facts.append(fact("sampled", len(records)))
    if answer["intent"] == "anomalies":
        flags = [card for card in records if card["reason"] in FLAGS]
        facts.append(fact("flagged", len(flags)))
        if flags:
            findings.append("flagged")
        elif not any(Decimal(evidence["paper", row.reference].local["filled"]) > 0 for row in sample):
            findings.append("no_fills")
        elif not missing:
            findings.append("no_flags")
        # Put material findings ahead of missing evidence. When there are
        # none, keep normal orders as inspectable examples from the sample.
        records.sort(key=lambda r: 0 if r["reason"] in FLAGS else 1 if r["reason"] == "missing_price" else 2)
    if missing:
        facts.append(fact("missing_price", missing))
        findings.append("missing_price")
    if len(rows) > DISPLAY:
        findings.append("truncated")
    answer["records"] = records[:DISPLAY]


async def plans(view, answer, plan_id, template, compare_ids=None):
    answer["citations"].append(cite("plans", view.at))
    findings = answer["findings"]
    wallet = await view.session.get(Wallet, view.user_id)
    if wallet is None:
        findings.append("no_plans")
        return
    after = await view.session.scalar(select(_round(view.user_id, wallet.sequence)))
    p = CopyPlan
    # The funding entry ties a plan to this practice round unambiguously.
    opened = select(Entry.detail["copy_id"].astext).where(
        Entry.user_id == view.user_id, Entry.kind == "COPY_START",
        Entry.sequence > after, Entry.sequence <= wallet.sequence, Entry.occurred_at <= view.at,
    )
    query = select(p).options(lazyload("*")).where(
        p.user_id == view.user_id, p.spec["origin"].astext == "strategy", p.started_at <= view.at,
        p.spec["template"].astext.in_(list(PARAM_LIMITS)), cast(p.id, String).in_(opened),
    )
    if plan_id:
        query = query.where(p.id == plan_id)
    if compare_ids:
        query = query.where(p.id.in_(compare_ids))
    if answer["symbol"]:
        query = query.where(p.symbol == answer["symbol"])
    if template:
        query = query.where(p.spec["template"].astext == template)
    hits = list(await view.session.scalars(query.order_by(
        (p.status == "STOPPED"), p.started_at.desc(), p.id.desc(),
    ).limit(DISPLAY + 1)))
    if not hits or (compare_ids and len(hits) != len(compare_ids)):
        findings.append("no_plans")
        return
    if compare_ids:
        hits.sort(key=lambda plan: compare_ids.index(plan.id))
    if len(hits) > DISPLAY:
        findings.append("truncated")
        hits = hits[:DISPLAY]
    # A promotion does not need a wallet entry. Also check its own clock
    # before exposing the current version or status after a replay rewind.
    future_action = select(VersionAction.request_id).where(
        VersionAction.owner == view.user_id, VersionAction.plan_id.in_([p.id for p in hits]),
        VersionAction.at > view.at, VersionAction.kind.in_(("promote", "rollback")),
    )
    if await future_inventory(view, wallet) or await view.session.scalar(select(future_action.exists())):
        findings.append("clock_gap")
        return
    if not all(_valid_release(p) for p in hits):
        findings.append("incomplete_release")
        return
    totals = await strategy_attribution.current_totals(view, hits, after, wallet.sequence)
    compare = answer["intent"] == "compare"
    verified = [r for r in totals.values() if r.verified and not r.unassigned]
    if len(verified) != len(hits) or any(r.fills and (r.realized is None or r.fees is None) for r in verified):
        findings.append("incomplete_release")
    if compare:
        _comparison(findings, hits, verified)
    for plan in hits:
        answer["records"].append(_strategy_record(plan, view.at, findings, totals.get(plan.id), not compare))


def _comparison(findings, plans, verified):
    if len(plans) < 2:
        findings.append("need_pair")
    if len({p.symbol for p in plans}) > 1:
        findings.append("mixed_symbols")
    if len(verified) == len(plans) and not any(r.fills for r in verified):
        findings.append("no_fills")
    elif any(r.closed < 5 for r in verified):
        findings.append("small_sample")


def _strategy_record(plan, at, findings, totals, explain):
    spec = plan.spec
    version = spec.get("version", 1)
    release = spec.get("release", str(plan.id))
    # Never attribute a shadow run or a previous activation of the same
    # version to the funded strategy being explained.
    verified = totals is not None and totals.verified
    events = [research.decision(e) for e in plan_diagnostics.funded(plan)
              if verified and type(e.get("version")) is int and e["version"] == version
              and e.get("release") == release and plan.started_at <= e["at"] <= at]
    recent = events[0] if events else None
    facts = [fact("budget", plan.budget, "USDT")]
    if recent and recent.get("signal") is not None:
        facts.append(fact("signal", recent["signal"], PAIRS[plan.symbol].base))
    if not recent and "no_evidence" not in findings:
        findings.append("no_evidence")
    params = {name: value for name, value in spec.get("params", {}).items()
              if name in PARAM_LIMITS[spec["template"]] and type(value) in (int, float)}
    record = dict(
        kind="strategy", reference=str(plan.id), at=recent["at"] if recent else at,
        symbol=plan.symbol, status=plan.status, version=version, template=spec["template"], params=params,
        reason=recent["reason"] if recent else "no_evidence", facts=facts,
    )
    if explain:
        # The diagnostics log is newest first and bounded per lane. Never
        # serialize the raw event, which can contain unrelated context.
        record["decisions"] = events[:DISPLAY]
    if not verified or totals.unassigned:
        return record
    record["release"] = release
    facts.extend([fact("fills", totals.fills), fact("closed", totals.closed)])
    if totals.fills:
        record["fill_order"] = f"copy-{totals.sequence}"
        if totals.fees is not None:
            facts.append(fact("fees", totals.fees, "USDT"))
        if totals.closed and totals.realized is not None:
            facts.append(fact("realized_pnl", totals.realized, "USDT"))
    return record


def _valid_release(plan):
    version = plan.spec.get("version", 1)
    release = plan.spec.get("release", str(plan.id))
    if type(version) is not int or not 1 <= version < 2**31 or not isinstance(release, str):
        return False
    try:
        return str(UUID(release)) == release
    except ValueError:
        return False


def outcome(row):
    if not row["closed"]:
        return "open" if row["fills"] else "idle"
    net = Decimal(row["realized_pnl"])
    return "gain" if net > 0 else "loss" if net < 0 else "even"


def _behavior(answer, report, days, end):
    """Use all active days, newest first. Idle dates neither extend nor break a run."""
    if not days:
        return
    facts, summary = answer["facts"], report["summary"]
    peak = max(day["fills"] for day in days)
    facts.extend([fact("peak_fills", peak), fact("peak_share", round(Decimal(peak) * 100 / summary["fills"], 2), "%")])
    if summary["closed"]:
        run = longest = 0
        for index, day in enumerate(days):
            run = run + 1 if outcome(day) == "loss" else 0
            if run > longest:
                longest = run
                start = max(day["time"], report["start"])
                last = min(end, days[index + 1 - run]["time"] + DAY) - 1
        facts.append(fact("loss_streak", longest))
        if longest:
            answer["citations"].append(cite("review", last, start=start))
    # Include the busiest date even if it falls outside the latest five.
    days.sort(key=lambda day: -day["fills"])


async def _checked_report(view, answer, start, end, filters, *, by_symbol=False):
    try:
        report = await review.review(view, start=start, end=end, by_symbol=by_symbol, **filters)
    except review.EvidenceGap as error:
        # The report and its CSV cannot display an incomplete aggregate.
        # Link the exact, owner-scoped source instead of a second broken report.
        answer["findings"].append("evidence_gap")
        answer["citations"].append(cite("review", end - 1, start=error.start))
        lookup = review.order_links(view, Entry.occurred_at, **filters).where(Entry.sequence == error.sequence)
        row = (await view.session.execute(lookup)).first()
        if row:
            answer["citations"].append(dict(cite("orders", row.occurred_at), reference=row.order_id,
                                            sequence=row.sequence))
        return None
    if report["summary"]["fees"] is None and "fee_gap" not in answer["findings"]:
        answer["findings"].append("fee_gap")
    answer["citations"].append(cite("review", end - 1, start=min(end - 1, report["start"])))
    return report


async def review_report(view, answer, window, filters):
    start, end = window
    breakdown = answer["intent"] != "behavior"
    report = await _checked_report(view, answer, start, end, filters, by_symbol=breakdown)
    if report is None:
        return
    summary = report["summary"]
    if breakdown and summary["fills"]:
        answer["research"]["attribution"] = research.attribution(report)
    findings, facts = answer["findings"], answer["facts"]
    for key in ("fills", "closed", "realized_pnl", "fees", "win_rate", "max_drawdown"):
        unit = "USDT" if key in ("realized_pnl", "fees") else "%" if key in ("win_rate", "max_drawdown") else ""
        if summary[key] is not None:
            facts.append(fact(key, summary[key], unit))
    findings.append(outcome(summary))
    if 0 < summary["closed"] < 5:
        findings.append("small_sample")
    if report["reset_at"] > start:
        findings.append("reset_window")
    days = [day for day in reversed(report["daily"]) if day["fills"]]
    if answer["intent"] in ("report", "behavior"):
        facts.extend([fact("active_days", len(days)), fact("wins", summary["wins"]), fact("losses", summary["losses"])])
    if answer["intent"] == "behavior":
        _behavior(answer, report, days, end)
    for day in days[:DISPLAY]:
        answer["records"].append(dict(
            kind="day", reference=datetime.fromtimestamp(day["time"], UTC).date().isoformat(),
            at=max(report["start"], day["time"]), symbol=answer["symbol"], reason=outcome(day),
            facts=[fact(k, day[k], "USDT" if k in ("realized_pnl", "fees") else "")
                   for k in ("fills", "closed", "realized_pnl", "fees") if day[k] is not None],
        ))
    if len(days) > DISPLAY:
        findings.append("truncated")
    if answer["intent"] != "report":
        return
    # Compare equal spans ending at the same UTC second of day. Never fill
    # pre-enrollment time or a prior round with an invented zero baseline.
    offset = ((end - start + DAY - 1) // DAY) * DAY
    prior_start, prior_end = start - offset, end - offset
    first = await view.session.scalar(select(func.min(Entry.occurred_at)).where(Entry.user_id == view.user_id))
    if not summary["closed"] or first is None or max(first, report["reset_at"]) > prior_start:
        findings.append("no_baseline")
        return
    previous = await _checked_report(view, answer, prior_start, prior_end, filters)
    if previous is None or not previous["summary"]["closed"]:
        findings.append("no_baseline")
        return
    prior = previous["summary"]
    facts.append(fact("prior_pnl", prior["realized_pnl"], "USDT"))
    for key, label in (("realized_pnl", "pnl_change"), ("fees", "fees_change")):
        if summary[key] is not None and prior[key] is not None:
            facts.append(fact(label, Decimal(summary[key]) - Decimal(prior[key]), "USDT"))
