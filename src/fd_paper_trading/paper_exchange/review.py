"""Owner-scoped order lifecycles and daily realized results, projected from the paper ledger."""

import csv
import io
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import Numeric, String, case, cast, func, literal, or_, select

from ..errors import APIError
from ..strategy.run_stats import max_drawdown
from .catalogue import DAY, GRANT
from .ledger_facts import COPY_FILLS, FILLS, ORDER_FILLS, PRICE_STEP
from .models import Entry, Trade, Wallet
from .portfolio import entry_record
from .rules import ZERO, number
from .account_context import AccountContext

PAGE_SIZE = 30
ORDER_COLUMNS = (
    "id", "sequence", "created_at", "updated_at", "symbol", "product", "side", "source", "leader",
    "status", "quantity", "filled", "remaining", "limit_price", "price", "fee", "realized_pnl", "template", "alias",
)
DAY_COLUMNS = ("time", "fills", "closed", "wins", "losses", "fees", "realized_pnl", "cumulative_pnl")


def ledger_events(exchange: AccountContext, *columns, symbol, product, source):
    # A copy plan is a cash sleeve. Only individual buy/sell executions represent orders.
    manual = Trade.id.is_not(None)
    copy = Entry.kind.in_(COPY_FILLS)
    origin = func.coalesce(Entry.detail["origin"].astext, "copy")
    sources = {"manual": manual, None: or_(manual, copy),
               **{kind: copy & (origin == kind) for kind in ("copy", "strategy", "trader", "bot")}}
    query = (
        select(*columns).select_from(Entry)
        .outerjoin(Trade, (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id))
        .where(Entry.user_id == exchange.user_id, sources[source])
    )
    if symbol:
        query = query.where(func.coalesce(Trade.symbol, Entry.detail["symbol"].astext) == symbol)
    if product:
        query = query.where(func.coalesce(Trade.product, Entry.detail["product"].astext) == product)
    return query


def order_links(exchange, *columns, order_id=None, order_ids=None, **filters):
    # A partial GTC fill creates a child trade. The parent owns the residual and
    # the cancel endpoint. Group BEFORE paging so even late closes stay together.
    parent = Trade.plan["parent_id"].astext
    key = func.coalesce(parent, cast(Trade.id, String), literal("copy-") + cast(Entry.sequence, String))
    links = ledger_events(
        exchange, Entry.sequence, key.label("order_id"), Trade.status,
        ((Trade.plan["time_in_force"].astext == "IOC")
         & (cast(Entry.detail["remaining"].astext, Numeric) > 0)).label("ioc_partial"),
        case((parent.is_(None), func.coalesce(Trade.created_at, Entry.occurred_at))).label("created_at"),
        case((parent.is_(None), Trade.status)).label("root"), *columns, **filters,
    )
    if order_ids is not None:
        links = links.where(key.in_(order_ids))
    if order_id is not None:
        # A position or earlier receipt may identify a child fill. Resolve it
        # within the same owner and snapshot before selecting the full timeline.
        if order_id.startswith("copy-"):
            if not order_id.isascii() or not order_id[5:].isdecimal():
                raise APIError("not_found", "Order not found", 404)
        else:
            try:
                trade_id = UUID(order_id)
            except ValueError:
                raise APIError("not_found", "Order not found", 404) from None
            order_id = (
                select(func.coalesce(parent, cast(Trade.id, String)))
                .where(Trade.user_id == exchange.user_id, Trade.id == trade_id)
                .correlate(None).scalar_subquery()
            )
        links = links.where(key == order_id)
    return links


def order_status(links):
    root = func.max(links.c.root)
    return case(
        (func.bool_or(links.c.ioc_partial), "PARTIAL"),
        ((root == "PENDING") & func.bool_or(links.c.root.is_(None)), "PARTIAL"),
        (root.in_(("PENDING", "CANCELLED")), root),
        (func.bool_or(links.c.status == "ACTIVE"), "ACTIVE"),
        (func.bool_or(links.c.status == "LIQUIDATED"), "LIQUIDATED"),
        else_=func.coalesce(root, "FILLED"),
    )


def _order_query(exchange, limit, *, start, end, before, status, **filters):
    links = order_links(exchange, **filters).cte()
    state = order_status(links)
    first = func.min(links.c.sequence)
    created = func.min(links.c.created_at)
    orders = select(links.c.order_id, first.label("first"), state.label("status")).group_by(links.c.order_id)
    if start is not None:
        orders = orders.having(created >= start)
    if end is not None:
        orders = orders.having(created < end)
    if before is not None:
        orders = orders.having(first < before)
    if status:
        orders = orders.having(state == status)
    page = orders.order_by(first.desc()).limit(limit).subquery()
    return (
        select(page.c.order_id, page.c.status, Entry, Trade)
        .select_from(page).join(links, links.c.order_id == page.c.order_id)
        .join(Entry, (Entry.sequence == links.c.sequence) & (Entry.user_id == exchange.user_id))
        .outerjoin(Trade, (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id))
        .order_by(page.c.first.desc(), Entry.sequence)
    )


def _order(order_id, status, entries):
    with localcontext() as ctx:
        ctx.prec = 110
        return _lifecycle(order_id, status, entries)


def _lifecycle(order_id, status, entries):
    first = entries[0]
    fills = [e for e in entries if e["kind"] in ORDER_FILLS]
    filled = sum((Decimal(e["quantity"]) for e in fills), ZERO)
    remaining = Decimal(fills[-1].get("remaining", "0") if fills else first["quantity"])
    if first["kind"] == "COPY_SELL" and "remaining" not in first:
        # A copy exit requests the whole position. A thin book can leave a
        # residual for a later attempt, recorded as a separate execution.
        remaining = Decimal(first["copy_quantity"])
    # Exits have their own prices in the timeline. Do not average them into entry price.
    price = None
    if filled:
        gross = sum(
            Decimal(level["quantity"]) * Decimal(level["price"])
            for event in fills for level in event.get("fills") or [event]
        )
        price = (gross / filled).quantize(PRICE_STEP)
    settled = [Decimal(e["realized_pnl"]) for e in entries if e.get("realized_pnl") is not None]
    return {
        "id": order_id, "sequence": first["sequence"], "status": status,
        "created_at": first.get("created_at", first["time"]), "updated_at": max(e["time"] for e in entries),
        "symbol": first["symbol"], "product": first["product"], "side": first["side"],
        "source": first.get("origin", "copy") if first["kind"] in COPY_FILLS else "manual",
        "leader": first.get("leader"), "template": first.get("template"), "alias": first.get("alias"),
        "quantity": number(filled + remaining), "filled": number(filled), "remaining": number(remaining),
        "price": number(price), "limit_price": first.get("limit_price"),
        "fee": number(sum((Decimal(e["fee"]) for e in entries if e["fee"]), ZERO)),
        "realized_pnl": number(sum(settled)) if settled else None, "entries": entries,
    }


async def _orders(exchange, filters, limit=None):
    # Use a single database snapshot for both the order state and all its events.
    # The unpaginated CSV cursor holds only one order's events in Python at a time.
    query = _order_query(exchange, limit, **filters).execution_options(yield_per=128)
    rows = await exchange.session.stream(query)
    current = state = plan = None
    entries = []
    async for order_id, status, entry, trade in rows:
        if entries and order_id != current:
            yield {**_order(current, state, entries), "plan": plan}
            entries, plan = [], None
        current, state = order_id, status
        if trade and not (trade.plan or {}).get("parent_id"):
            plan = trade.plan
        entries.append(entry_record(entry, trade))
    if entries:
        yield {**_order(current, state, entries), "plan": plan}


async def selected_orders(exchange, ids):
    """Hydrate only the current cross-account page, using the same paper lifecycle as /orders."""
    if not ids:
        return {}
    filters = dict(order_ids=ids, symbol=None, product=None, source=None, status=None, start=None, end=None, before=None)
    return {order["id"]: order async for order in _orders(exchange, filters)}


async def orders(exchange: AccountContext, filters: dict) -> dict:
    items = [row async for row in _orders(exchange, filters, PAGE_SIZE + 1)]
    before = items[PAGE_SIZE - 1]["sequence"] if len(items) > PAGE_SIZE else None
    return {"items": items[:PAGE_SIZE], "before": before}


async def orders_csv(exchange: AccountContext, filters: dict):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=ORDER_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    async for item in _orders(exchange, filters):
        writer.writerow(item)
        if output.tell() >= 16_384:
            yield output.getvalue()
            output.seek(0)
            output.truncate()
    yield output.getvalue()


def realized_amount():
    # Event amounts already include assigned fees, funding and option premium.
    # Trade.realized_pnl is cumulative and is only a fallback for legacy fills.
    return func.coalesce(
        cast(Entry.detail["realized_pnl"].astext, Numeric),
        case((Entry.kind.in_(("SELL", "CLOSED", "LIQUIDATED", "EXPIRED")), Trade.realized_pnl)),
    )


async def _daily(exchange, wallet, start, end, filters):
    # The reset and subsequent trades can have the same clock tick. Use the
    # ledger sequence, bounded by the wallet snapshot even during concurrent writes.
    after = 0
    if wallet.reset_at:
        after = await exchange.session.scalar(
            select(func.max(Entry.sequence)).where(
                Entry.user_id == exchange.user_id, Entry.kind == "RESET", Entry.sequence <= wallet.sequence,
            )
        )
    realized = realized_amount()
    day = Entry.occurred_at // DAY * DAY
    query = ledger_events(
        exchange, day.label("time"), func.count().label("fills"), func.count(realized).label("closed"),
        func.count().filter(realized > 0).label("wins"), func.count().filter(realized < 0).label("losses"),
        func.coalesce(func.sum(Entry.fee), ZERO).label("fees"),
        func.coalesce(func.sum(realized), ZERO).label("realized_pnl"), **filters,
    ).where(
        Entry.kind.in_(FILLS), Entry.occurred_at >= start, Entry.occurred_at < end,
        Entry.sequence > after, Entry.sequence <= wallet.sequence,
    ).group_by(day)
    return {row["time"]: row for row in (await exchange.session.execute(query)).mappings()}


def _metrics(row):
    return {**row, "fees": number(row["fees"]), "realized_pnl": number(row["realized_pnl"])}


async def review(exchange: AccountContext, *, start, end, **filters) -> dict:
    tomorrow = (exchange.clock() // DAY + 1) * DAY
    end = min(end, tomorrow) if end is not None else tomorrow
    start = max(0, end - 30 * DAY) if start is None else start
    if end <= start or end - start > 366 * DAY:
        raise APIError("invalid_range", "Choose a review period of up to 366 days through today")
    wallet = await exchange.session.get(Wallet, exchange.user_id)
    reset_at = wallet.reset_at if wallet else 0
    start = min(end, max(start, reset_at))
    results = await _daily(exchange, wallet, start, end, filters) if wallet and start < end else {}
    daily = []
    equity = [GRANT]
    empty = dict(fills=0, closed=0, wins=0, losses=0, fees=ZERO, realized_pnl=ZERO)
    totals = empty.copy()
    first_day = start - start % DAY if start < end else end
    for ts in range(first_day, end, DAY):
        day = results.get(ts, empty)
        for key in totals:
            totals[key] += day[key]
        equity.append(GRANT + totals["realized_pnl"])
        daily.append({"time": ts, **_metrics(day), "cumulative_pnl": number(totals["realized_pnl"])})
    rate = Decimal(totals["wins"]) / totals["closed"] if totals["closed"] else None
    summary = {
        **_metrics(totals),
        "win_rate": number(rate * 100) if rate is not None else None,
        "max_drawdown": number(max_drawdown(equity) * 100),
    }
    return {"summary": summary, "start": start, "end": end, "reset_at": reset_at, "daily": daily}


def review_csv(report: dict) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=DAY_COLUMNS)
    writer.writeheader()
    writer.writerows(report["daily"])
    return output.getvalue()
