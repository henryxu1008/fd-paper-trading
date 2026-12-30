"""Private attribution of local trader copies, including stopped plans."""
from uuid import UUID

from sqlalchemy import BigInteger, case, cast, func, select, tuple_

from ..errors import APIError
from .copy_receipts import PRICE_PATTERN, numeric_fact, paper_fills
from .execution_quality import elapsed, slippage
from .ledger_facts import ZERO, number
from .models import ARCHIVED_TRADER, CopyPlan, Entry, Publication
from .rankings import active_listing

PAGE = 20
TRIGGERS = ("SIGNAL", "MIRROR", "MANUAL", "STOP_LOSS", "TAKE_PROFIT", "SOURCE_ENDED")


def _scope(owner: UUID, *, archived=False):
    return (
        CopyPlan.user_id == owner, ARCHIVED_TRADER if archived else CopyPlan.spec["origin"].astext == "trader",
        CopyPlan.spec["publication_id"].astext == CopyPlan.leader,
    )


async def archive(db, owner: UUID, before: UUID | None):
    scope = _scope(owner, archived=True)
    p = CopyPlan
    query = select(p.id, p.symbol, p.started_at, p.spec["alias"].astext.label("alias")).where(*scope)
    if before is not None:
        stamp = await db.scalar(select(p.started_at).where(*scope, p.id == before))
        if stamp is None:
            raise APIError("not_found", "Unknown trader copy", 404)
        query = query.where(tuple_(p.started_at, p.id) < (stamp, before))
    rows = (await db.execute(query.order_by(p.started_at.desc(), p.id.desc()).limit(PAGE + 1))).mappings().all()
    return {"items": [dict(row) for row in rows[:PAGE]], "before": rows[PAGE - 1].id if len(rows) > PAGE else None}


def _signal_at():
    raw = numeric_fact("signal_at", r"^[1-9][0-9]{0,11}$")
    return case(((func.jsonb_typeof(Entry.detail["signal_at"]) == "number")
                 & (raw <= Entry.occurred_at), cast(raw, BigInteger)))


def _receipts(plan):
    d = Entry.detail
    reason = d["reason"].astext
    return select(
        Entry.sequence, Entry.occurred_at, Entry.kind, Entry.fee,
        case((reason.in_(TRIGGERS), reason), else_="OTHER").label("reason"),
        numeric_fact("quantity").label("quantity"), numeric_fact("price", PRICE_PATTERN).label("price"),
        numeric_fact("arrival_price", PRICE_PATTERN).label("arrival"),
        _signal_at().label("signal_at"),
        case((Entry.kind == "COPY_SELL", numeric_fact("realized_pnl"))).label("pnl"),
    ).where(*paper_fills(plan, "trader"), d["publication_id"].astext == plan.leader)


def _detail(r):
    side = "BUY" if r.kind == "COPY_BUY" else "SELL"
    signal = r.signal_at if r.reason == "SIGNAL" else None
    return {
        "sequence": r.sequence, "time": r.occurred_at, "side": side, "reason": r.reason,
        "quantity": number(r.quantity), "price": number(r.price), "fee": number(r.fee), "realized": number(r.pnl),
        "signal_seconds": elapsed(signal, r.occurred_at), "slippage_bps": slippage(r.price, r.arrival, side),
    }


def _signals():
    # A signal bar may have multiple partial exits on either side. Keep only
    # unambiguous 1:1 pairs, never multiply two sets of fills in a join.
    bar, feed = _signal_at(), Entry.detail["source"].astext
    return select(
        Entry.kind, feed.label("feed"), bar.label("bar"),
        func.min(Entry.occurred_at).label("at"),
        func.min(numeric_fact("price", PRICE_PATTERN)).label("price"),
    ).select_from(Entry).where(
        Entry.detail["reason"].astext == "SIGNAL", feed.in_(("public", "local_synthetic", "binance_spot")),
    ).group_by(Entry.kind, feed, bar).having(
        func.count() == 1,
        # A watermark can end at the very first slice of a partial sale.
        # Do not classify it as a completed exit or discard it before COUNT.
        (Entry.kind == "COPY_BUY") | (func.min(numeric_fact("copy_quantity")) == 0),
    )


async def _comparison(db, plan, watermark):
    # Never expose source rows, sizes, or individual prices. Revoking public
    # statistics removes the comparison, not the follower's own evidence.
    publication = _signals().join(Publication, Entry.detail["publication_id"].astext == Publication.id)
    source = active_listing(publication).where(
        Publication.id == plan.leader, Publication.share_performance, CopyPlan.symbol == plan.symbol,
        Entry.occurred_at >= Publication.started_at, *paper_fills(CopyPlan),
    ).subquery()
    own = _signals().where(
        *paper_fills(plan, "trader"), Entry.detail["publication_id"].astext == plan.leader,
        Entry.sequence <= watermark,
    ).subquery()
    a, b = source.c, own.c
    direction = case((b.kind == "COPY_BUY", 10000), else_=-10000)
    gap = direction * (b.price - a.price) / func.nullif(a.price, 0)
    row = (await db.execute(select(
        func.count().label("matched"), func.round(func.avg(gap), 4).label("gap"),
        func.round(func.avg(b.at - a.at), 2).label("lag"),
    ).select_from(own).join(
        source, (a.kind == b.kind) & (a.feed == b.feed) & (a.bar == b.bar),
    ).where(b.at >= a.at, b.price > 0, a.price > 0).having(func.count() >= 3))).one_or_none()
    if row:
        return {"matched": row.matched, "mean_gap_bps": number(row.gap), "mean_lag_seconds": number(row.lag)}
    return None


async def attribution(db, owner: UUID, pid: UUID, before: int | None, as_of: int | None):
    plan = (await db.execute(select(CopyPlan.id, CopyPlan.user_id, CopyPlan.symbol, CopyPlan.leader).where(
        *_scope(owner), CopyPlan.id == pid,
    ))).one_or_none()
    if plan is None:
        raise APIError("not_found", "Unknown trader copy", 404)

    # Summary never follows the page cursor. Its high-water mark also pins
    # the page read under READ COMMITTED if another fill lands in between.
    query = _receipts(plan)
    if as_of is not None:
        query = query.where(Entry.sequence <= as_of)
    facts = query.subquery()
    r = facts.c
    exits = func.count().filter(r.kind == "COPY_SELL")
    totals = await db.execute(select(
        r.reason, func.count().label("fills"), exits.label("exits"), func.max(r.sequence).label("last"),
        case((func.count(r.fee) == func.count(), func.sum(r.fee))).label("fees"),
        case((exits == func.count(r.pnl), func.coalesce(func.sum(r.pnl), ZERO))).label("realized"),
    ).group_by(r.reason).order_by(r.reason))
    groups = totals.all()
    watermark = max((g.last for g in groups), default=0)
    page = query.where(Entry.sequence <= watermark)
    if before is not None:
        page = page.where(Entry.sequence < before)
    rows = (await db.execute(page.order_by(Entry.sequence.desc()).limit(PAGE + 1))).all()
    return {
        "plan_id": pid, "as_of": watermark, "before": rows[PAGE - 1].sequence if len(rows) > PAGE else None,
        "comparison": await _comparison(db, plan, watermark) if watermark else None,
        "groups": [
            {"reason": g.reason, "fills": g.fills, "exits": g.exits,
             "fees": number(g.fees), "realized": number(g.realized)}
            for g in groups
        ],
        "items": [_detail(r) for r in rows[:PAGE]],
    }
