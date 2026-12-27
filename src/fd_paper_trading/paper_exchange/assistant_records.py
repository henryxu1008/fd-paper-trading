"""Bounded, owner-scoped projections for the simulation assistant.

Order records use the same grouping, fill calculations and frozen benchmarks
as the order center. No account directory or exchange adapter is consulted.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import String, cast, func, literal, select
from sqlalchemy.orm import lazyload

from . import execution_quality, order_evidence, plan_diagnostics, review
from .catalogue import DAY, PAIRS
from .ledger_facts import number
from .models import CopyPlan, Entry, Wallet
from .strategy_parameters import PARAM_LIMITS

DISPLAY = 5
ADVERSE_BPS = Decimal("10")
FLAGS = ("liquidated", "partial", "adverse")


def fact(key, value, unit=""):
    return dict(key=key, value=number(value) if isinstance(value, Decimal) else str(value), unit=unit)


def cite(source, at, *, start=None, provider=None):
    return dict(source=source, at=at, provider=provider, start=start)


def _round(owner):
    # Reset and order commands may share one clock tick. Match the immutable
    # sequence boundary used in review, including for exact references.
    last = select(func.max(Entry.sequence)).where(Entry.user_id == owner, Entry.kind == "RESET")
    return func.coalesce(last.correlate(None).scalar_subquery(), 0)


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
    ).having(func.min(links.c.sequence) > _round(view.user_id), func.max(links.c.sequence) <= wallet.sequence,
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


async def plans(view, answer, plan_id, template):
    answer["citations"].append(cite("plans", view.at))
    p = CopyPlan
    # The funding entry ties a plan to this practice round unambiguously.
    opened = select(Entry.detail["copy_id"].astext).where(
        Entry.user_id == view.user_id, Entry.kind == "COPY_START",
        Entry.sequence > _round(view.user_id), Entry.occurred_at <= view.at,
    )
    query = select(p).options(lazyload("*")).where(
        p.user_id == view.user_id, p.spec["origin"].astext == "strategy", p.started_at <= view.at,
        p.spec["template"].astext.in_(list(PARAM_LIMITS)), cast(p.id, String).in_(opened),
    )
    if plan_id:
        query = query.where(p.id == plan_id)
    if answer["symbol"]:
        query = query.where(p.symbol == answer["symbol"])
    if template:
        query = query.where(p.spec["template"].astext == template)
    hits = list(await view.session.scalars(query.order_by(
        (p.status == "STOPPED"), p.started_at.desc(), p.id.desc(),
    ).limit(DISPLAY + 1)))
    findings = answer["findings"]
    if not hits:
        findings.append("no_plans")
    if len(hits) > DISPLAY:
        findings.append("truncated")
    for plan in hits[:DISPLAY]:
        spec = plan.spec
        version = spec.get("version", 1)
        release = spec.get("release", str(plan.id))
        # Never attribute a shadow run or a previous activation of the same
        # version to the funded strategy being explained.
        recent = next((e for e in plan_diagnostics.funded(plan) if e.get("version") == version
                       and e.get("release") == release and e["at"] <= view.at), None)
        facts = [fact("budget", plan.budget, "USDT")]
        if recent and recent.get("signal") is not None:
            facts.append(fact("signal", recent["signal"], PAIRS[plan.symbol].base))
        if not recent and "no_evidence" not in findings:
            findings.append("no_evidence")
        params = {name: value for name, value in spec.get("params", {}).items()
                  if name in PARAM_LIMITS[spec["template"]] and type(value) in (int, float)}
        answer["records"].append(dict(
            kind="strategy", reference=str(plan.id), at=recent["at"] if recent else view.at,
            symbol=plan.symbol, status=plan.status, version=version, template=spec["template"], params=params,
            reason=recent["reason"] if recent else "no_evidence", facts=facts,
        ))


def outcome(row):
    if not row["closed"]:
        return "open" if row["fills"] else "idle"
    net = Decimal(row["realized_pnl"])
    return "gain" if net > 0 else "loss" if net < 0 else "even"


async def review_report(view, answer, window, filters):
    start, end = window
    report = await review.review(view, start=start, end=end, **filters)
    summary = report["summary"]
    findings, facts = answer["findings"], answer["facts"]
    answer["citations"].append(cite("review", end - 1, start=min(end - 1, report["start"])))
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
    for day in days[:DISPLAY]:
        answer["records"].append(dict(
            kind="day", reference=datetime.fromtimestamp(day["time"], UTC).date().isoformat(),
            at=max(report["start"], day["time"]), symbol=answer["symbol"], reason=outcome(day),
            facts=[fact(k, day[k], "USDT" if k in ("realized_pnl", "fees") else "")
                   for k in ("fills", "closed", "realized_pnl", "fees")],
        ))
    if len(days) > DISPLAY:
        findings.append("truncated")
    if answer["intent"] != "report":
        return
    facts.extend([fact("active_days", len(days)), fact("wins", summary["wins"]), fact("losses", summary["losses"])])
    # Compare equal spans ending at the same UTC second of day. Never fill
    # pre-enrollment time or a prior round with an invented zero baseline.
    offset = ((end - start + DAY - 1) // DAY) * DAY
    prior_start, prior_end = start - offset, end - offset
    first = await view.session.scalar(select(func.min(Entry.occurred_at)).where(Entry.user_id == view.user_id))
    if not summary["closed"] or first is None or max(first, report["reset_at"]) > prior_start:
        findings.append("no_baseline")
        return
    answer["citations"].append(cite("review", prior_end - 1, start=prior_start))
    prior = (await review.review(view, start=prior_start, end=prior_end, **filters))["summary"]
    if not prior["closed"]:
        findings.append("no_baseline")
        return
    facts.append(fact("prior_pnl", prior["realized_pnl"], "USDT"))
    for key, label in (("realized_pnl", "pnl_change"), ("fees", "fees_change")):
        facts.append(fact(label, Decimal(summary[key]) - Decimal(prior[key]), "USDT"))
