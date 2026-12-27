"""Batch hydration shared by execution analysis and the order detail timeline."""
from collections import defaultdict
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import and_, select, tuple_
from sqlalchemy.orm import load_only

from . import execution_quality, review
from .ledger_facts import COPY_FILLS
from .models import CopyPlan, Entry
from .order_history import OrderChange
from .quant_models import Decision
from .venue_accounts import VenueEvent
from .venue_control import Plan, VenueOrder
from .venue_statement import VenueDay, VenuePosting


@dataclass
class Evidence:
    local: dict | None = None
    close: str | None = None
    order: VenueOrder | None = None
    entry: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)
    trades: list = field(default_factory=list)

    def metrics(self, row):
        if self.local:
            return execution_quality.paper(self.local, self.close)
        return execution_quality.remote(
            row, self.changes, [fill for fill, _, _ in self.trades], entry=self.entry,
            created=self.order.created_at if self.order else None,
            pending=bool(self.order and self.order.links().get("pending")),
            native_group=bool(self.order and self.order.fields.get("native") and self.order.links().get("group_id")),
        )


async def _paper(exchange, refs, evidence):
    local = await review.selected_orders(exchange, refs)
    keys = defaultdict(list)
    for ref, order in local.items():
        item = evidence["paper", ref]
        item.local = order
        e = order["entries"][0]
        if e.get("reason") == "SIGNAL" and e.get("strategy_release") and e.get("signal_at") is not None:
            try:
                key = UUID(e["copy_id"]), UUID(e["strategy_release"]), e["signal_at"]
            except (KeyError, AttributeError, TypeError, ValueError):
                # A legacy entry without a valid release cannot identify a decision.
                continue
            keys[key].append(item)
    if not keys:
        return
    d = Decision
    decisions = await exchange.session.execute(select(d.plan_id, d.release, d.bar_end, d.result).join(
        CopyPlan, CopyPlan.id == d.plan_id,
    ).where(CopyPlan.user_id == exchange.user_id, ~d.shadow,
            tuple_(d.plan_id, d.release, d.bar_end).in_(list(keys))))
    for plan, release, end, result in decisions:
        for item in keys[plan, release, end]:
            if result.get("side") == item.local["side"]:
                item.close = result.get("close")


async def live_orders(exchange, refs):
    if not refs:
        return {}
    orders = await exchange.session.scalars(select(VenueOrder).where(
        VenueOrder.owner == exchange.user_id, VenueOrder.request_id.in_([UUID(ref) for ref in refs]),
    ))
    return {str(o.request_id): o for o in orders}


async def _intents(exchange, rows, evidence):
    # A grant may have been replaced. Follow the immutable wallet sequence,
    # not the plan's current cursor, market price or most recent release.
    orders = await live_orders(exchange, rows)
    keys = defaultdict(list)
    for ref, order in orders.items():
        if order.binding != rows[ref].binding:
            continue
        item = evidence["live", ref]
        item.order = order
        seq = (order.routing or {}).get("signal_sequence")
        if order.plan_id and type(seq) is int:
            keys[order.plan_id, order.binding, seq].append(item)
    if not keys:
        return
    legs = await exchange.session.execute(select(
        Entry.detail, Entry.kind, Entry.sequence, Plan.id, Plan.binding, Plan.source_id,
    ).join(Plan, Plan.owner == Entry.user_id).where(
        Entry.user_id == exchange.user_id, Entry.kind.in_(COPY_FILLS),
        tuple_(Plan.id, Plan.binding, Entry.sequence).in_(list(keys)),
    ))
    for leg, kind, seq, plan, binding, source in legs:
        for item in keys[plan, binding, seq]:
            order = item.order
            if (leg.get("copy_id") == str(source) and leg.get("symbol") == order.fields["symbol"]
                    and kind == "COPY_" + order.fields["side"] and order.fields["product"] == "spot"
                    and leg.get("strategy_release") == order.routing.get("source_release")):
                item.entry = dict(sequence=seq, sample=leg.get("sample"), signal_at=leg.get("signal_at"),
                                  price=leg.get("price"))


async def _fills(exchange, keys, detail):
    e, d = VenueEvent, VenueEvent.data
    query = select(e.binding, d)
    if detail:
        # Daily statements contain many unrelated balances. Only the timeline
        # needs the posting and day status, never the entire statement.
        p, day = VenuePosting, VenueDay
        query = query.add_columns(p, day).select_from(e).outerjoin(p, and_(
            p.owner == e.user_id, p.binding == e.binding, p.event_key == e.event_key,
        )).outerjoin(day, and_(
            day.owner == p.owner, day.binding == p.binding, day.day == p.day,
        )).options(load_only(p.at, p.data), load_only(day.through, day.blocked, day.reference))
    fills = await exchange.session.execute(query.where(
        e.user_id == exchange.user_id, d["kind"].astext == "fill",
        tuple_(e.binding, d["product"].astext, d["symbol"].astext, d["order_id"].astext).in_(list(keys)),
    ).order_by(e.at, e.event_key))
    for binding, fill, *posting in fills:
        key = binding, fill["product"], fill["symbol"], fill["order_id"]
        keys[key].trades.append((fill, *(posting or (None, None))))


async def load(exchange, rows, *, detail=False):
    evidence = {(r.origin, r.reference): Evidence() for r in rows}
    await _paper(exchange, [r.reference for r in rows if r.origin == "paper"], evidence)
    await _intents(exchange, {r.reference: r for r in rows if r.origin == "live"}, evidence)
    changes, keys = {}, {}
    for row in rows:
        if row.origin == "paper":
            continue
        ref = row.origin, row.reference
        changes[ref] = evidence[ref]
        if detail and row.imported:
            changes["imported", row.imported] = evidence[ref]
        if row.environment == "live" and not row.ambiguous and row.venue_order_id:
            keys[row.binding, row.product, row.symbol, row.venue_order_id] = evidence[ref]
    if changes:
        c = OrderChange
        records = await exchange.session.scalars(select(c).where(
            c.owner == exchange.user_id, tuple_(c.origin, c.reference).in_(list(changes)),
        ).order_by(c.id))
        for change in records:
            changes[change.origin, change.reference].changes.append(change.public())
    if keys:
        await _fills(exchange, keys, detail)
    return evidence
