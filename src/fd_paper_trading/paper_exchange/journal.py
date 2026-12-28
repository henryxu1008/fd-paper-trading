"""Private annotations. Order identity, state and realized amounts always come from the ledger."""

import csv
from io import StringIO
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String, and_, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB
from . import access, review
from .ledger_projection import realized_amount, settlement_gap
from .models import Entry, Trade
from .operations import _cell
from .rules import number
from .service import Exchange


class Journal(ExchangeBase):
    __tablename__ = "exchange_journal"
    __table_args__ = (CheckConstraint("rating BETWEEN 1 AND 5"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    notes: Mapped[str] = mapped_column(String(2000))
    tags: Mapped[list[str]] = mapped_column(JSONB)
    emotion: Mapped[str] = mapped_column(String(16))
    rating: Mapped[int]
    updated_at: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[UUID]


def _orders(exchange, *, symbol=None, product=None, order_id=None, annotated=False):
    links = review.order_links(
        exchange,
        func.coalesce(Trade.symbol, Entry.detail["symbol"].astext).label("symbol"),
        func.coalesce(Trade.product, Entry.detail["product"].astext).label("product"),
        func.coalesce(Trade.side, Entry.detail["side"].astext).label("side"),
        Entry.kind, realized_amount().label("net"),
        symbol=symbol, product=product, source=None, order_id=order_id,
    ).subquery()
    # Each parent and all its fills share symbol, product and side. Unlike the
    # position P&L, event P&L is incremental even for several partial exits.
    gap = settlement_gap(links.c.kind, links.c.net)
    query = select(
        links.c.order_id, func.min(links.c.sequence).label("seq"),
        func.min(links.c.created_at).label("created_at"), review.order_status(links).label("status"),
        func.min(links.c.symbol).label("symbol"), func.min(links.c.product).label("product"),
        func.min(links.c.side).label("side"), gap.label("incomplete"),
        case((~gap, func.sum(links.c.net))).label("realized_pnl"),
    ).group_by(links.c.order_id)
    if not annotated:
        return query
    # Restrict the input to this owner's matching annotations before grouping.
    # The composite primary key guarantees at most one note per order.
    return (
        query.join(Journal, and_(Journal.user_id == exchange.user_id, Journal.order_id == links.c.order_id))
        .group_by(Journal.user_id, Journal.order_id)
        .add_columns(Journal.rating, Journal.tags, Journal.emotion, Journal.updated_at, Journal.version)
    )


async def _lookup(exchange: Exchange, order_id: str):
    order = (await exchange.session.execute(_orders(exchange, order_id=order_id))).mappings().one_or_none()
    if not order:
        raise APIError("not_found", "Order not found", 404)
    note = await exchange.session.get(Journal, (exchange.user_id, order.order_id))
    return order, note


def _item(order, note):
    return {
        "order_id": order.order_id, "created_at": order.created_at, "status": order.status,
        "symbol": order.symbol, "product": order.product, "side": order.side,
        "realized_pnl": number(order.realized_pnl),
        "notes": note.notes if note else "", "tags": note.tags if note else [],
        "emotion": note.emotion if note else None, "rating": note.rating if note else None,
        "updated_at": note.updated_at if note else None, "version": str(note.version) if note else None,
    }


async def read(exchange, order_id):
    return _item(*await _lookup(exchange, order_id))


async def change(exchange, order_id, version, fields=None):
    # session_owner holds the user lock for the transaction, including first
    # insert. A fresh revision on every save also prevents delete/recreate ABA.
    order, note = await _lookup(exchange, order_id)
    if (note.version if note else None) != version:
        raise APIError("journal_conflict", "This journal entry changed. Reload it before saving.", 409)
    if fields is None:
        await exchange.session.delete(note)
        result = None
    else:
        if not note:
            note = Journal(user_id=exchange.user_id, order_id=order.order_id)
            exchange.session.add(note)
        note.notes, note.tags = fields.notes, fields.tags
        note.rating, note.emotion = fields.rating, fields.emotion
        note.updated_at, note.version = access.now(), uuid4()
        result = _item(order, note)
    await exchange.session.commit()
    return result


def _matched(exchange, filters):
    query = _orders(exchange, symbol=filters.symbol, product=filters.product, annotated=True)
    if filters.emotion:
        query = query.where(Journal.emotion == filters.emotion)
    if filters.tag:
        query = query.where(Journal.tags.contains([filters.tag]))
    if filters.q:
        tag = func.jsonb_array_elements_text(Journal.tags).column_valued("keyword")
        query = query.where(or_(
            Journal.notes.icontains(filters.q, autoescape=True),
            select(1).where(tag.icontains(filters.q, autoescape=True)).exists(),
        ))
    return query.cte()


def _items(exchange, matches):
    # Fetch full notes for the page or download only.
    c = matches.c
    return select(
        c.seq, c.order_id, c.created_at, c.status, c.symbol, c.product, c.side,
        cast(c.realized_pnl, String).label("realized_pnl"),
        c.rating, c.tags, c.emotion, c.updated_at, c.version, Journal.notes,
    ).join(Journal, and_(Journal.user_id == exchange.user_id, Journal.order_id == c.order_id)).order_by(c.seq.desc())


def _stats(matches, group=None):
    c = matches.c
    query = select(
        func.count().label("count"),
        func.count(c.realized_pnl).label("settled"),
        cast(func.round(func.avg(c.rating), 2), String).label("avg_rating"),
        case((~func.bool_or(c.incomplete), cast(func.sum(c.realized_pnl), String))).label("realized_pnl"),
    )
    if group is not None:
        query = query.add_columns(group).group_by(group).order_by(func.count().desc(), group)
    return query


def _array(query, *, key=None):
    rows = query.subquery()
    ordering = (rows.c["count"].desc(), rows.c[key]) if key else (rows.c.seq.desc(),)
    return select(func.jsonb_agg(aggregate_order_by(rows.table_valued(), *ordering), type_=JSONB)).scalar_subquery()


async def search(exchange, filters):
    # One statement and snapshot. The cursor limits only items. Only the tag
    # breakdown expands multiple tags; totals always count distinct orders.
    matches = _matched(exchange, filters)
    page = _items(exchange, matches).limit(review.PAGE_SIZE + 1)
    if filters.before is not None:
        page = page.where(matches.c.seq < filters.before)
    tag = func.jsonb_array_elements_text(matches.c.tags).column_valued("tag", joins_implicitly=True)
    query = _stats(matches).add_columns(
        _array(page).label("items"),
        _array(_stats(matches, matches.c.emotion), key="emotion").label("by_emotion"),
        _array(_stats(matches, tag).limit(30), key="tag").label("by_tag"),
    )
    row = dict((await exchange.session.execute(query)).mappings().one())
    items = row.pop("items") or []
    before = items[review.PAGE_SIZE - 1]["seq"] if len(items) > review.PAGE_SIZE else None
    for item in items:
        del item["seq"]
    return {"items": items[:review.PAGE_SIZE], "before": before,
            "by_tag": row.pop("by_tag") or [], "by_emotion": row.pop("by_emotion") or [], "summary": row}


async def export_csv(exchange, filters):
    # Bound the authenticated transaction and do not hold a user row lock
    # while a slow client downloads the file. Never silently truncate a report.
    output = StringIO(newline="")
    columns = ("order_id", "created_at", "symbol", "product", "side", "status", "realized_pnl",
               "updated_at", "emotion", "rating", "tags", "notes")
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore", quoting=csv.QUOTE_ALL)
    writer.writeheader()
    query = _items(exchange, _matched(exchange, filters)).limit(10_001)
    rows = await exchange.session.stream(query.execution_options(yield_per=128))
    count = 0
    async for row in rows.mappings():
        if count >= 10_000:
            raise APIError("export_limit", "Narrow the journal filters to 10000 records or fewer", 422)
        count += 1
        writer.writerow({**row, "notes": _cell(row.notes), "tags": _cell(", ".join(row.tags))})
    return output.getvalue()
