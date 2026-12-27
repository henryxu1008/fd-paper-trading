"""Opt-in community statistics. Only aggregates may leave the venue."""

from sqlalchemy import Numeric, case, cast, func, select

from .catalogue import DAY
from .ledger_facts import COPY_FILLS
from .models import CopyPlan, Entry, Publication


def with_performance(query, now: int, days: int, *, listings: set[str] | None = None):
    # A publication id is rotated on every opt-in, even when the alias and
    # private plan are reused. Exclude followers, pre-publication and manual
    # fills. Read only frozen ledger facts, never the owner's current balance.
    pnl = cast(Entry.detail["realized_pnl"].astext, Numeric)
    proceeds = cast(Entry.detail["copy_change"].astext, Numeric)
    basis = func.sum(proceeds - pnl).filter(Entry.kind == "COPY_SELL")
    fills = (
        select(
            Publication.id.label("listing"), func.count().label("fills"),
            func.count(pnl).label("exits"), func.count().filter(pnl > 0).label("wins"),
            func.round(100 * func.sum(pnl) / func.nullif(basis, 0), 2).label("realized_pct"),
        )
        .select_from(Entry)
        .join(Publication, Entry.detail["publication_id"].astext == Publication.id)
        .join(CopyPlan, CopyPlan.id == Publication.plan_id)
        .where(
            Publication.share_performance, Entry.user_id == CopyPlan.user_id,
            Entry.kind.in_(COPY_FILLS), Entry.detail["origin"].astext == "strategy",
            Entry.occurred_at >= Publication.started_at, Entry.occurred_at > now - days * DAY,
            Entry.occurred_at <= now,
        )
        .group_by(Publication.id)
    )
    # A profile or feed page must not aggregate every unrelated strategy.
    if listings is not None:
        fills = fills.where(Publication.id.in_(listings))
    fills = fills.subquery()
    stats = func.json_build_object(
        "fills", func.coalesce(fills.c.fills, 0), "exits", func.coalesce(fills.c.exits, 0),
        "wins", func.coalesce(fills.c.wins, 0), "realized_pct", fills.c.realized_pct,
    )
    return query.outerjoin(fills, fills.c.listing == Publication.id).add_columns(
        case((Publication.share_performance, stats)).label("performance")
    )
