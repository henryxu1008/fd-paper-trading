"""Opt-in listing statistics. No amounts or private identifiers in public responses."""
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, array_agg

from ..errors import APIError
from ..persistence.models import User
from .catalogue import DAY
from .copy_receipts import PRICE_PATTERN, numeric_fact, paper_fills
from .models import CopyPlan, Entry, Publication


def active_listing(query):
    """One visibility boundary for the directory, comparisons and live signals."""
    return query.join(CopyPlan, Publication.plan_id == CopyPlan.id).join(
        User, CopyPlan.user_id == User.id,
    ).where(User.is_active, CopyPlan.status.in_(("RUNNING", "SELLING")))


def _observations(now: int, days: int, listings: set[str] | None):
    # Publication IDs rotate even on same-alias republication. A matching ID
    # alone cannot establish ownership: followers also record that public ID.
    price = numeric_fact("price", PRICE_PATTERN)
    cash, size = numeric_fact("copy_cash"), numeric_fact("copy_quantity")
    # Published templates are USDT spot only. Sample post-fill NAV at that
    # execution's price. No live quotes, hypothetical exits or missing-as-0.
    equity = case(((cash >= 0) & (size >= 0) & (price > 0), cash + size * price))
    sale = Entry.kind == "COPY_SELL"
    pnl = numeric_fact("realized_pnl")
    # Proceeds and realized P&L already include commissions on disposal.
    basis = numeric_fact("copy_change") - pnl
    query = (
        select(
            Publication.id.label("listing"), Entry.sequence, Entry.user_id,
            (Entry.occurred_at - Entry.occurred_at % DAY).label("day"), sale.label("sale"),
            case((sale, pnl)).label("pnl"), case((sale & (basis > 0), basis)).label("basis"),
            equity.label("equity"),
        )
        .select_from(Entry)
        .join(Publication, Entry.detail["publication_id"].astext == Publication.id)
        .join(CopyPlan, CopyPlan.id == Publication.plan_id)
        .where(
            Publication.share_performance, *paper_fills(CopyPlan),
            Entry.occurred_at >= Publication.started_at, Entry.occurred_at > now - days * DAY,
            Entry.occurred_at <= now,
        )
    )
    if listings is not None:
        query = query.where(Publication.id.in_(listings))
    facts = query.subquery()
    peak = func.max(facts.c.equity).over(partition_by=facts.c.listing, order_by=facts.c.sequence)
    return select(facts, peak.label("peak")).subquery()


def _totals(facts):
    f = facts.c
    fills, exits = func.count(), func.count().filter(f.sale)
    basis = case((func.count(f.basis) == exits, func.sum(f.basis)))
    drawdown = 100 * (f.peak - f.equity) / func.nullif(f.peak, 0)
    measured = (fills >= 2) & (func.count(f.equity) == fills) & (func.min(f.peak) > 0)
    return select(
        f.listing, fills.label("fills"), exits.label("exits"), func.count().filter(f.pnl > 0).label("wins"),
        func.count(f.day.distinct()).filter(f.sale).label("sell_days"), basis.label("basis"),
        (100 * func.sum(f.pnl) / basis).label("gain"),
        case((measured, func.max(drawdown))).label("drawdown"),
    ).group_by(f.listing).subquery()


def _attach(query, totals):
    s = totals.c
    stats = func.json_build_object(
        "fills", func.coalesce(s.fills, 0), "exits", func.coalesce(s.exits, 0),
        "wins", func.coalesce(s.wins, 0), "realized_pct", func.round(s.gain, 2),
    )
    return query.outerjoin(totals, s.listing == Publication.id).add_columns(
        case((Publication.share_performance, stats)).label("performance"),
        s.sell_days, s.gain, s.drawdown, func.round(s.drawdown, 2).label("drawdown_pct"),
    )


def assessment(row):
    if row.performance is None:
        return None
    # Compare unrounded numerics: a small loss must not become a flat return.
    gain, drawdown = row.gain, row.drawdown
    grade = None
    # Multiple partial exits on one day must not manufacture a track record.
    if (row.sell_days or 0) >= 3 and gain is not None and drawdown is not None:
        if gain > 0 and drawdown <= 5:
            grade = "A"
        elif gain >= 0 and drawdown <= 15:
            grade = "B"
        else:
            grade = "C"
    return {"grade": grade, "sell_days": row.sell_days or 0,
            "drawdown_pct": float(row.drawdown_pct) if drawdown is not None else None}


def with_performance(query, now: int, days: int, *, listings: set[str] | None = None):
    return _attach(query, _totals(_observations(now, days, listings)))


async def evidence(db, viewer: UUID, listing: str, now: int, days: int):
    # Check active publication, consent, totals and day contributions in one
    # statement. A withdrawal cannot leave an independently cached breakdown.
    source = _observations(now, days, {listing})
    # Cap private links even if a large exit is split over many ticks. The
    # count and P&L still use every fill, and the full wallet ledger remains.
    rank = func.row_number().over(partition_by=source.c.day, order_by=source.c.sequence.desc())
    facts = select(source, rank.label("recent")).cte()
    f = facts.c
    totals = _totals(facts)
    own = array_agg(aggregate_order_by(f.sequence, f.sequence.desc())).filter(f.user_id == viewer, f.recent <= 20)
    daily = select(
        f.listing, f.day, func.count().label("fills"), func.count().filter(f.sale).label("exits"),
        func.sum(f.pnl).label("pnl"), own.label("orders"),
    ).group_by(f.listing, f.day).subquery()
    d = daily.c
    visible = active_listing(select(CopyPlan.leader, CopyPlan.user_id).select_from(Publication)).where(
        Publication.id == listing, Publication.share_performance,
    )
    query = _attach(visible, totals)
    query = query.outerjoin(daily, d.listing == Publication.id).add_columns(
        d.day, d.fills, d.exits, d.orders, func.round(100 * d.pnl / totals.c.basis, 4).label("contribution"),
    ).order_by(d.day.desc())
    rows = (await db.execute(query)).all()
    if not rows:
        raise APIError("trader_unavailable", "Shared performance is unavailable", 404)
    row = rows[0]
    return {
        "listing": listing, "days": days, "as_of": now,
        "performance": row.performance, "assessment": assessment(row),
        **({"leader": row.leader} if row.user_id == viewer else {}),
        "daily": [
            {"day": r.day, "fills": r.fills, "exits": r.exits,
             "contribution_pp": float(r.contribution) if r.contribution is not None else None,
             **({"orders": r.orders} if r.user_id == viewer else {})}
            for r in rows if r.day is not None
        ],
    }
