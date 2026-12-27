"""Read-only order lifecycles. Recovery belongs to the original execution routes."""
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import String, and_, cast, func, or_, select, tuple_
from sqlalchemy.orm import load_only

from ..api.errors import APIError
from . import access, connections, execution_diagnostics, order_index, review, venue_book
from .catalogue import PAIRS
from .matching import FILLS
from .order_history import OrderChange
from .venue_accounts import VenueEvent
from .venue_amend import Amendment
from .venue_control import VenueOrder
from .venue_client import VenueError
from .venue_config import accounts
from .venue_statement import VenueDay, VenuePosting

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


async def _live_links(exchange, rows):
    ids = [UUID(r.reference) for r in rows if r.origin == "live"]
    if not ids:
        return {}
    orders = await exchange.session.scalars(select(VenueOrder).where(
        VenueOrder.owner == exchange.user_id, VenueOrder.request_id.in_(ids),
    ))
    return {str(o.request_id): dict(o.links(), native=o.fields.get("native")) for o in orders}


async def page(exchange, filters):
    owner = exchange.user_id
    directory = _directory(owner)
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
    if filters.before:
        stamp, origin, reference = filters.before.split(".")
        query = query.where(tuple_(r.updated_at, r.origin, r.reference) < (int(stamp), origin, reference))
    query = query.order_by(r.updated_at.desc(), r.origin.desc(), r.reference.desc()).limit(filters.limit + 1)
    rows = (await exchange.session.execute(query)).mappings().all()
    before = None
    if len(rows) > filters.limit:
        rows = rows[:-1]
        last = rows[-1]
        before = f"{last.updated_at}.{last.origin}.{last.reference}"
    local = await review.selected_orders(exchange, [r.reference for r in rows if r.origin == "paper"])
    links = await _live_links(exchange, rows)
    items = []
    for row in rows:
        item = _summary(row, local.get(row.reference) if row.origin == "paper" else None)
        if row.origin == "live":
            item.update(links.get(row.reference, {}))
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


async def _remote_history(exchange, row):
    change = OrderChange
    keys = [and_(change.origin == row.origin, change.reference == row.reference)]
    if row.imported:
        keys.append(and_(change.origin == "imported", change.reference == row.imported))
    changes = await exchange.session.scalars(select(change).where(
        change.owner == exchange.user_id, or_(*keys),
    ).order_by(change.id))
    events = [c.public() for c in changes]
    postings = []
    if row.environment != "live" or row.ambiguous or not row.venue_order_id:
        return events, postings
    # Exchange fill IDs are scoped by account and market. Never assign an
    # unlinked trade or count a cumulative order observation as a fill.
    e = VenueEvent
    d = e.data
    p, day = VenuePosting, VenueDay
    fills = await exchange.session.execute(select(d, p, day).select_from(e).outerjoin(p, and_(
        p.owner == e.user_id, p.binding == e.binding, p.event_key == e.event_key,
    )).outerjoin(day, and_(
        day.owner == p.owner, day.binding == p.binding, day.day == p.day,
    )).options(
        # Do not fetch the whole daily statement (including every valuation
        # point and balance) for each individual fill.
        load_only(p.at, p.data), load_only(day.through, day.blocked, day.reference),
    ).where(
        e.user_id == exchange.user_id, e.binding == row.binding, d["kind"].astext == "fill",
        d["product"].astext == row.product, d["symbol"].astext == row.symbol,
        d["order_id"].astext == row.venue_order_id, d["side"].astext == row.side,
    ).order_by(e.at, e.event_key))
    for fill, posting, statement in fills:
        if fill["quantity"] is None or Decimal(fill["quantity"]) <= 0:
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
    local = None
    if origin == "paper":
        local = (await review.selected_orders(exchange, [reference]))[reference]
        events = _paper_history(local)
    else:
        events, postings = await _remote_history(exchange, row)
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
        order.update((await _live_links(exchange, [row])).get(reference, {}))
        attempts = await exchange.session.scalars(select(Amendment).where(
            Amendment.owner == owner, Amendment.target == UUID(reference),
        ).order_by(Amendment.revision))
        amendments = [attempt.public() for attempt in attempts]
    diagnostics = execution_diagnostics.paper(order, local) if local else await execution_diagnostics.remote(
        exchange.session, owner, row, events, postings, attributed, order.get("pending"),
    )
    return dict(
        owner_id=owner, order=order, events=events, amendments=amendments, diagnostics=diagnostics,
        opening_unitemized=format(row.opening_unitemized, "f") if row.opening_unitemized else None,
        attributed=local["filled"] if local else format(attributed, "f") if row.environment == "live" else None,
        fees=[dict(asset=k, amount=format(v, "f")) for k, v in sorted(fees.items())],
    )
