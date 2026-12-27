"""One owner-scoped SQL index over the independent execution ledgers.

Group and link orders before filtering or paging. This projection has no
access to clients, signing, order submission or the paper matching engine.
"""
from sqlalchemy import BigInteger, Boolean, Numeric, String, and_, case, cast, column, func, literal, or_, select, union_all, values

from .demo_records import DemoRun, SandboxOrder
from .ledger_projection import order_links, order_status
from .models import Entry, Trade
from .order_history import OrderChange, imported_ref
from .order_receipts import TERMINAL
from .venue_models import Plan, VenueOrder
from .venue_snapshots import VenueEvent


def _rows(origin, reference, at, product, symbol, side, source, status, active, *, binding=None,
          price=None, quantity=None, filled=None, client=None, remote=None, busy=None, venue=None,
          imported=None, conflict=False, ambiguous=False, liquidated=False):
    def text(value):
        return cast(value, String)

    return select(
        literal(origin).label("origin"), text(reference).label("reference"), at.label("at"),
        product.label("product"), symbol.label("symbol"), side.label("side"), source.label("source"),
        status.label("status"), active.label("active"), text(binding).label("binding"),
        text(price).label("price"), text(quantity).label("quantity"), text(filled).label("filled"),
        text(client).label("client_id"), text(remote).label("venue_order_id"), text(venue).label("venue"),
        cast(busy, BigInteger).label("busy_until"), text(imported).label("imported"),
        cast(conflict, Boolean).label("conflict"), cast(ambiguous, Boolean).label("ambiguous"),
        cast(liquidated, Boolean).label("liquidated"),
    )


def _paper(exchange):
    links = order_links(
        exchange, func.coalesce(Trade.symbol, Entry.detail["symbol"].astext).label("symbol"),
        func.coalesce(Trade.product, Entry.detail["product"].astext).label("product"),
        func.coalesce(Trade.side, Entry.detail["side"].astext).label("side"),
        case((Trade.id.is_not(None), "manual"), else_=func.coalesce(Entry.detail["origin"].astext, "copy")).label("source"),
        # Remainder cancellation, open child lots and liquidation are
        # independent facts. Preserve even a partially filled forced exit.
        or_(Trade.status == "LIQUIDATED", Trade.plan["exit"].astext == "LIQUIDATED",
            Entry.kind == "LIQUIDATED", Entry.detail["reason"].astext == "LIQUIDATED").label("liquidated"),
        Entry.occurred_at, symbol=None, product=None, source=None,
    ).cte()
    c = links.c
    return _rows(
        "paper", c.order_id, func.max(c.occurred_at), func.max(c.product), func.max(c.symbol),
        func.max(c.side), func.max(c.source), order_status(links),
        func.coalesce(func.bool_or(c.status.in_(("PENDING", "ACTIVE"))), False),
        liquidated=func.coalesce(func.bool_or(c.liquidated), False),
    ).group_by(c.order_id)


def _demo(owner):
    d = SandboxOrder
    return _rows(
        "demo", d.request_id, d.updated_at, literal("spot"), d.symbol, d.side,
        case((DemoRun.request_id.is_not(None), "rehearsal"), else_="manual"), d.status, d.status.not_in(TERMINAL),
        binding=d.binding, price=d.price, quantity=d.quantity, filled=d.filled, client=d.client_id,
        remote=d.venue_order_id, busy=d.busy_until, venue=d.venue,
    ).select_from(d).outerjoin(DemoRun, and_(
        DemoRun.user_id == d.user_id, DemoRun.request_id == d.request_id,
    )).where(d.user_id == owner)


def _external(owner):
    v, e = VenueOrder, VenueEvent
    history = select(e.binding, e.at, e.data, imported_ref(e).label("ref")).where(
        e.user_id == owner, e.data["kind"].astext == "order",
    ).cte()
    h, f = history.c, v.fields
    d = h.data
    # Trust a native order ID within its exact market, or the validated
    # request link stored during import when the acknowledgement was lost.
    def match(key):
        return select(v.request_id, h.ref, h.at, h.data).select_from(v).join(history, and_(
            h.binding == v.binding, d["product"].astext == f["product"].astext,
            d["symbol"].astext == f["symbol"].astext, key,
        )).where(v.owner == owner)

    # Keep disjoint equality joins. An OR on the two IDs made PostgreSQL
    # compare every intent to every observation on a busy market.
    pairs = union_all(
        match(d["id"].astext == v.venue_order_id).where(v.venue_order_id.is_not(None)),
        match(d["request_id"].astext == cast(v.request_id, String)).where(
            v.venue_order_id.is_(None), d["request_id"].astext.is_not(None),
        ),
    ).subquery().c
    links = select(
        *pairs,
        func.count().over(partition_by=pairs.request_id).label("observations"),
        func.count().over(partition_by=pairs.ref).label("intents"),
        func.row_number().over(partition_by=pairs.request_id, order_by=pairs.ref).label("position"),
    ).cte()
    link = links.c
    obs = link.data
    # Independent acknowledgements can conflict before the matching order
    # even appears in history. Never assign one fill to two local intents.
    duplicates = func.count().over(partition_by=(
        v.binding, f["product"].astext, f["symbol"].astext, v.venue_order_id,
    ))
    duplicate = func.coalesce(or_(
        link.observations > 1, link.intents > 1, and_(v.venue_order_id.is_not(None), duplicates > 1),
    ), False)
    mismatch = or_(
        obs["side"].astext != f["side"].astext,
        cast(obs["quantity"].astext, Numeric) != cast(f["quantity"].astext, Numeric),
        cast(obs["price"].astext, Numeric) != cast(f["price"].astext, Numeric),
        cast(obs["filled"].astext, Numeric) != cast(v.filled, Numeric),
        obs["status"].astext != v.status,
    )
    live = _rows(
        "live", v.request_id, func.greatest(v.created_at, link.at), f["product"].astext, f["symbol"].astext,
        f["side"].astext, case((v.plan_id.is_(None), "manual"), else_=func.coalesce(Plan.kind, "plan")),
        v.status, v.status.not_in(TERMINAL), binding=v.binding, price=f["price"].astext,
        quantity=f["quantity"].astext, filled=v.filled, client=v.client_id,
        remote=func.coalesce(v.venue_order_id, case((~duplicate, obs["id"].astext))),
        busy=v.busy_until, imported=case((duplicate, None), else_=link.ref),
        conflict=func.coalesce(or_(duplicate, mismatch), False), ambiguous=duplicate,
    ).select_from(v).outerjoin(links, and_(
        link.request_id == v.request_id, link.position == 1,
    )).outerjoin(Plan, and_(
        Plan.id == v.plan_id, Plan.owner == v.owner, Plan.binding == v.binding,
    )).where(v.owner == owner)
    imported = _rows(
        "imported", h.ref, h.at, d["product"].astext, d["symbol"].astext, d["side"].astext,
        literal("imported"), d["status"].astext, d["status"].astext.not_in(TERMINAL), binding=h.binding,
        price=d["price"].astext, quantity=d["quantity"].astext, filled=d["filled"].astext, remote=d["id"].astext,
    ).where(~select(link.ref).where(link.ref == h.ref).exists())
    return live, imported


def _changes(owner):
    c = OrderChange
    by_order = (c.origin, c.reference)
    # Preserve the original account label even after a rename. Use the last
    # observation only for ordering and the current verification state.
    first = func.first_value(c.account).over(partition_by=by_order, order_by=c.id)
    return select(c.origin, c.reference, c.venue, c.site, first.label("account"), c.at, c.operation).where(
        c.owner == owner,
    ).distinct(*by_order).order_by(*by_order, c.id.desc()).cte()


def _fills(owner):
    """Combine itemized fills with only the uncovered part of a verified opening.

    A window keeps the order and its fills in one account/market partition.
    A late pre-observation fill replaces historical coverage, never a fill
    that occurred after the observed cumulative amount.
    """
    e = VenueEvent
    d, base = e.data, e.opening_fill
    is_fill = d["kind"].astext == "fill"
    product, symbol = d["product"].astext, d["symbol"].astext
    oid = case((is_fill, d["order_id"].astext), else_=d["id"].astext)
    cutoff = func.max(cast(base["at"].astext, BigInteger)).over(partition_by=(e.binding, product, symbol, oid))
    rows = select(
        e.binding, product.label("product"), symbol.label("symbol"), oid.label("order_id"), e.at,
        is_fill.label("itemized"), case((is_fill, d["side"].astext), else_=base["side"].astext).label("side"),
        case((is_fill, cast(d["quantity"].astext, Numeric))).label("quantity"), cutoff.label("cutoff"),
        cast(base["filled"].astext, Numeric).label("initial"),
    ).where(e.user_id == owner, or_(
        and_(is_fill, d["order_id"].astext.is_not(None)),
        and_(d["kind"].astext == "order", base["filled"].astext.is_not(None)),
    )).subquery().c
    by_order = (rows.binding, rows.product, rows.symbol, rows.order_id)
    old = func.coalesce(func.sum(rows.quantity).filter(rows.at <= rows.cutoff), 0)
    initial = func.max(rows.initial)
    remainder = func.greatest(func.coalesce(initial, 0) - old, 0)
    incomplete = func.bool_or(and_(rows.itemized, or_(
        rows.quantity.is_(None), rows.quantity <= 0, rows.side.is_(None),
    )))
    side, last_side = func.min(rows.side), func.max(rows.side)
    conflict = and_(initial.is_not(None), or_(old > initial, side != last_side, incomplete))
    return select(
        *by_order, (func.coalesce(func.sum(rows.quantity), 0) + remainder).label("total"),
        remainder.label("opening_unitemized"), conflict.label("opening_conflict"),
        incomplete.label("incomplete"), side.label("side"), last_side.label("last_side"),
        func.max(rows.at).label("at"),
    ).group_by(*by_order).cte()


def _fill_join(f, r):
    return and_(~r.ambiguous, f.binding == r.binding, f.product == r.product,
                f.symbol == r.symbol, f.order_id == r.venue_order_id)


def _fill_difference(f, r, live):
    return or_(
        f.side != r.side, f.last_side != r.side, f.incomplete, f.opening_conflict, f.total > cast(r.quantity, Numeric),
        and_(live, func.coalesce(f.total, 0) != cast(r.filled, Numeric)),
    )


async def receipt_gap(db, account, opened_at):
    """Use the same exact linkage and quantity checks as the order center."""
    orders, fills = union_all(*_external(account.owner)).cte(), _fills(account.owner)
    r, f = orders.c, fills.c
    query = select(literal(True)).select_from(orders).outerjoin(fills, _fill_join(f, r)).where(
        r.binding == account.binding, or_(func.greatest(r.at, f.at) >= opened_at, f.opening_conflict),
        or_(r.conflict, _fill_difference(f, r, True),
            and_(r.status.in_(("partial", "filled")), r.filled.is_(None))),
    ).limit(1)
    return bool(await db.scalar(query))


def index(exchange, accounts):
    """Only the internal columns used for joins contain bindings. Callers must whitelist the result."""
    owner = exchange.user_id
    source = union_all(_paper(exchange), _demo(owner), *_external(owner)).cte()
    return _project(owner, source, accounts)


def delegated(owner):
    """The same import conflicts and observation state for strategy attribution."""
    live, _ = _external(owner)
    return _project(owner, live.cte(), [])


def _project(owner, source, accounts):
    changes, fills = _changes(owner), _fills(owner)
    # A missing or revoked binding leaves historical orders visible but
    # removes the lookup action. No native credentials enter this query.
    directory = values(
        column("demo", Boolean), column("binding", String), column("venue", String),
        column("site", String), column("name", String), column("ready", Boolean), name="directory",
    ).data(accounts or [(False, "", None, None, None, False)])
    r, a, c, f = source.c, directory.c, changes.c, fills.c
    live = r.origin.in_(("live", "imported"))
    environment = case((live, "live"), else_=r.origin)
    ready = func.coalesce(a.ready, False)
    discrepancy = _fill_difference(f, r, live)
    reason = case(
        (r.liquidated, "liquidated"),
        (r.status.in_(("unknown", "cancel_pending", "submitting", "rejected")), func.lower(r.status)),
        (c.operation == "unverified", "unverified"),
        (r.conflict, "order_mismatch"),
        (discrepancy, "fill_mismatch"),
        (and_(r.origin != "paper", r.active, ~ready), "unbound"),
    )
    return select(
        r.origin, r.reference, environment.label("environment"), r.product, r.symbol, r.side, r.source,
        r.status, r.active, r.price, r.quantity, r.filled, r.client_id, r.venue_order_id, r.busy_until,
        func.coalesce(c.venue, r.venue, a.venue).label("venue"), func.coalesce(c.site, a.site).label("site"),
        func.coalesce(c.account, a.name).label("account"), a.name.label("current_account"),
        func.greatest(r.at, c.at, f.at).label("updated_at"), reason.label("attention"),
        and_(r.origin.in_(("live", "demo")), r.active, ready).label("recoverable"),
        r.binding, r.imported, r.ambiguous, f.opening_unitemized,
        r.conflict, func.coalesce(discrepancy, False).label("fill_conflict"),
    ).select_from(source).outerjoin(changes, and_(
        c.origin == r.origin, c.reference == r.reference,
    )).outerjoin(directory, and_(
        a.demo == (r.origin == "demo"), a.binding == r.binding, or_(live, a.venue == r.venue),
    )).outerjoin(fills, and_(live, _fill_join(f, r))).cte()
