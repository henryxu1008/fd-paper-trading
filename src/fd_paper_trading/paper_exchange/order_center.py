"""Read-only order lifecycles. Recovery belongs to the original execution routes."""
from collections import defaultdict
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import String, and_, cast, func, or_, select, tuple_

from ..api.errors import APIError
from . import access, connections, execution_diagnostics, execution_quality, order_evidence, order_index, review, venue_book
from .catalogue import DAY, PAIRS
from .matching import FILLS
from .venue_amend import Amendment
from .venue_control import VenueOrder
from .venue_client import VenueError
from .venue_config import accounts

PUBLIC = (
    "origin", "reference", "environment", "venue", "site", "account", "current_account",
    "symbol", "product", "side", "source", "status", "active", "price", "quantity", "filled",
    "client_id", "venue_order_id", "updated_at", "attention", "recoverable",
)


def _directory(owner):
    try:
        live = accounts(owner)
    except VenueError:
        # Broken operator configuration cannot strand the paper ledger or
        # grant a lookup to a different live account.
        live = []
    rows = [(False, a.binding, a.venue, a.site, a.id, a.has_reader) for a in live]
    for venue in ("okx", "binance"):
        if conn := connections._connection(owner, venue):
            rows.append((True, conn.binding, venue, conn.client.adapter.site, None, True))
    return rows


def _summary(row, local):
    result = {key: row[key] for key in PUBLIC}
    # External adapters accept only USDT instruments. Paper prices retain
    # the native quotation currency even though fees settle in practice USDT.
    result["quote"] = PAIRS[row.symbol].quote if row.origin == "paper" else "USDT"
    if local:
        result.update(price=local["limit_price"] or local["price"], filled=local["filled"], quantity=local["quantity"])
    result["busy"] = bool(row.busy_until and row.busy_until > access.now())
    return result


def _links(order):
    return dict(order.links(), native=order.fields.get("native"))


async def _select(exchange, directory, filters, limit, *, before=None, since=None):
    owner = exchange.user_id
    r = order_index.index(exchange, directory).c
    query = select(*r)
    for key in ("environment", "venue", "symbol", "source"):
        if value := getattr(filters, key):
            query = query.where(r[key] == value)
    if filters.account:
        query = query.where(func.coalesce(r.current_account, r.account) == filters.account)
    if filters.q:
        groups = select(cast(VenueOrder.request_id, String)).where(
            VenueOrder.owner == owner, VenueOrder.routing["group_id"].astext == filters.q,
        )
        query = query.where(or_(r.reference == filters.q, r.client_id == filters.q, r.venue_order_id == filters.q,
                                and_(r.origin == "live", r.reference.in_(groups))))
    if filters.view == "attention":
        query = query.where(r.attention.is_not(None))
    elif filters.view != "all":
        query = query.where(r.active == (filters.view == "open"))
    if since is not None:
        query = query.where(r.updated_at >= since)
    if before:
        stamp, origin, reference = before.split(".")
        query = query.where(tuple_(r.updated_at, r.origin, r.reference) < (int(stamp), origin, reference))
    query = query.order_by(r.updated_at.desc(), r.origin.desc(), r.reference.desc()).limit(limit + 1)
    return (await exchange.session.execute(query)).mappings().all()


async def quality(exchange, filters):
    owner, now = exchange.user_id, exchange.clock()
    limit = execution_quality.LIMIT
    since = now - filters.window_days * DAY if filters.window_days else None
    rows = await _select(exchange, _directory(owner), filters, limit, since=since)
    sample = rows[:limit]
    evidence = await order_evidence.load(exchange, sample)
    groups = defaultdict(list)
    for row in sample:
        groups[row.origin].append(evidence[row.origin, row.reference].metrics(row))
    return dict(owner_id=owner, as_of=now, limit=limit, truncated=len(rows) > limit,
                groups=[execution_quality.summarize(key, groups[key]) for key in sorted(groups)])


async def page(exchange, filters):
    owner = exchange.user_id
    directory = _directory(owner)
    rows = await _select(exchange, directory, filters, filters.limit, before=filters.before)
    before = None
    if len(rows) > filters.limit:
        rows = rows[:-1]
        last = rows[-1]
        before = f"{last.updated_at}.{last.origin}.{last.reference}"
    local = await review.selected_orders(exchange, [r.reference for r in rows if r.origin == "paper"])
    orders = await order_evidence.live_orders(exchange, [r.reference for r in rows if r.origin == "live"])
    items = []
    for row in rows:
        item = _summary(row, local.get(row.reference) if row.origin == "paper" else None)
        if row.origin == "live" and row.reference in orders:
            item.update(_links(orders[row.reference]))
        items.append(item)
    return dict(
        owner_id=owner, before=before, accounts=sorted(name for demo, _, _, _, name, _ in directory if not demo),
        items=items,
    )


def _paper_history(order):
    events = []
    for e in order["entries"]:
        fee = Decimal(e["fee"]).copy_negate() if e.get("fee") is not None else None
        events.append(dict(
            at=e["time"], operation="ledger", kind=e["kind"], event_id=str(e["sequence"]),
            quantity=e.get("quantity"), price=e.get("price"), fill=e["kind"] in FILLS,
            fee=format(fee, "f") if fee is not None else None, fee_asset="USDT" if fee is not None else None,
            levels=[dict(quantity=l["quantity"], price=l["price"]) for l in e.get("fills") or ()],
        ))
    return events


def _remote_history(row, evidence):
    events = list(evidence.changes)
    postings = []
    for fill, posting, statement in evidence.trades:
        if fill["side"] != row.side or fill["quantity"] is None or Decimal(fill["quantity"]) <= 0:
            continue
        # A joined key alone is insufficient after a partial restore. Use
        # the same signed amount and fee conversion as the statement writer.
        if posting and not posting.data.get("incomplete") and posting.data != venue_book.posting(fill):
            posting = None
        postings.append((posting, statement))
        events.append(dict(
            at=fill["at"], event_id=fill["id"], operation="fill", fill=True, price=fill["price"],
            quantity=fill["quantity"], fee=fill["fee"], fee_asset=fill["fee_asset"],
        ))
    return sorted(events, key=lambda item: item["at"]), postings


async def detail(exchange, origin, reference):
    owner = exchange.user_id
    r = order_index.index(exchange, _directory(owner)).c
    query = select(*r).where(r.origin == origin, r.reference == reference)
    row = (await exchange.session.execute(query)).mappings().one_or_none()
    if not row:
        raise APIError("not_found", "Order not found", 404)
    evidence = (await order_evidence.load(exchange, [row], detail=True))[origin, reference]
    local = evidence.local
    if origin == "paper":
        events = _paper_history(local)
    else:
        events, postings = _remote_history(row, evidence)
    fees = {}
    attributed = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 110
        for e in events:
            if e.get("fill") and e.get("quantity"):
                attributed += Decimal(e["quantity"])
            if e.get("fee") is not None and e.get("fee_asset"):
                asset = e["fee_asset"]
                fees[asset] = fees.get(asset, Decimal(0)) + Decimal(e["fee"])
    order, amendments = _summary(row, local), []
    if origin == "live":
        if evidence.order:
            order.update(_links(evidence.order))
        attempts = await exchange.session.scalars(select(Amendment).where(
            Amendment.owner == owner, Amendment.target == UUID(reference),
        ).order_by(Amendment.revision))
        amendments = [attempt.public() for attempt in attempts]
    diagnostics = execution_diagnostics.paper(order, local) if local else await execution_diagnostics.remote(
        exchange.session, owner, row, events, postings, attributed, order.get("pending"), evidence,
    )
    return dict(
        owner_id=owner, order=order, events=events, amendments=amendments, diagnostics=diagnostics,
        quality=evidence.metrics(row),
        opening_unitemized=format(row.opening_unitemized, "f") if row.opening_unitemized else None,
        attributed=local["filled"] if local else format(attributed, "f") if row.environment == "live" else None,
        fees=[dict(asset=k, amount=format(v, "f")) for k, v in sorted(fees.items())],
    )
