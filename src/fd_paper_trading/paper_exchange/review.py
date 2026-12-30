"""Owner-scoped order lifecycles and daily realized results, projected from the paper ledger."""

import csv
import io
import re
from decimal import Decimal, localcontext

from sqlalchemy import case, func, select, tuple_

from ..errors import APIError
from ..strategy.run_stats import max_drawdown
from .catalogue import DAY, GRANT, PAIRS
from .ledger_facts import CASH_PATTERN, COPY_FILLS, FILLS, ORDER_FILLS, PRICE_STEP, SETTLEMENTS
from .ledger_projection import entry_record, ledger_events, ledger_symbol, order_links, order_status, realized_amount
from .models import Entry, Trade, Wallet
from .rules import ZERO, number
from .account_context import AccountContext

PAGE_SIZE = 30
ORDER_COLUMNS = (
    "id", "sequence", "created_at", "updated_at", "symbol", "product", "side", "source", "leader",
    "status", "quantity", "filled", "remaining", "limit_price", "price", "fee", "realized_pnl", "template", "alias",
)
DAY_COLUMNS = ("time", "fills", "closed", "wins", "losses", "fees", "realized_pnl", "cumulative_pnl")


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
        select(page.c.order_id, page.c.status, Entry, Trade, realized_amount())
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
    settled = []
    complete = True
    for entry in entries:
        if entry["kind"] not in SETTLEMENTS:
            continue
        if re.fullmatch(CASH_PATTERN, str(entry.get("realized_pnl"))):
            settled.append(Decimal(str(entry["realized_pnl"])))
        else:
            # Keep the original order readable as evidence without publishing
            # an incomplete sum or leaking invalid numeric strings into charts.
            entry["realized_pnl"] = None
            complete = False
    return {
        "id": order_id, "sequence": first["sequence"], "status": status,
        "created_at": first.get("created_at", first["time"]), "updated_at": max(e["time"] for e in entries),
        "symbol": first["symbol"], "product": first["product"], "side": first["side"],
        "source": first.get("origin", "copy") if first["kind"] in COPY_FILLS else "manual",
        "leader": first.get("leader"), "template": first.get("template"), "alias": first.get("alias"),
        "quantity": number(filled + remaining), "filled": number(filled), "remaining": number(remaining),
        "price": number(price), "limit_price": first.get("limit_price"),
        "fee": number(sum((Decimal(e["fee"]) for e in entries if e["fee"]), ZERO)),
        "realized_pnl": number(sum(settled)) if complete and settled else None, "entries": entries,
    }


async def _orders(exchange, filters, limit=None):
    # Use a single database snapshot for both the order state and all its events.
    # The unpaginated CSV cursor holds only one order's events in Python at a time.
    query = _order_query(exchange, limit, **filters).execution_options(yield_per=128)
    rows = await exchange.session.stream(query)
    current = state = plan = None
    entries = []
    async for order_id, status, entry, trade, net in rows:
        if entries and order_id != current:
            yield {**_order(current, state, entries), "plan": plan}
            entries, plan = [], None
        current, state = order_id, status
        if trade and not (trade.plan or {}).get("parent_id"):
            plan = trade.plan
        entries.append(entry_record(entry, trade, net))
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


class EvidenceGap(APIError):
    def __init__(self, sequence, start):
        self.sequence = sequence
        self.start = start
        super().__init__("evidence_gap", "Incomplete settlement evidence in this review period", 409)


async def _breakdown(exchange, wallet, start, end, filters, by_symbol):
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
    dimensions = [day.label("time")]
    if by_symbol:
        # Unknown historical instruments form one unattributed group, never
        # an arbitrary label in a private answer or an unbounded dimension.
        dimensions.append(case((ledger_symbol().in_(list(PAIRS)), ledger_symbol())).label("symbol"))
    fills = ledger_events(
        exchange, *dimensions, Entry.sequence, Entry.kind, Entry.fee, realized.label("net"), **filters,
    ).where(
        Entry.kind.in_(FILLS), Entry.occurred_at >= start, Entry.occurred_at < end,
        Entry.sequence > after, Entry.sequence <= wallet.sequence,
    ).subquery().c
    query = select(
        fills.time, func.count().label("fills"), func.count(fills.net).label("closed"),
        func.count().filter(fills.net > 0).label("wins"), func.count().filter(fills.net < 0).label("losses"),
        # SUM alone drops missing values. Only publish a fee total when
        # every fill has a recorded fee, including an explicit zero.
        case((func.count(fills.fee) == func.count(), func.sum(fills.fee))).label("fees"),
        func.coalesce(func.sum(fills.net), ZERO).label("realized_pnl"),
        func.max(fills.sequence).filter(fills.kind.in_(SETTLEMENTS), fills.net.is_(None)).label("gap"),
    )
    if by_symbol:
        # One pass over the exact same ledger events for each projection.
        # GROUPING distinguishes a NULL symbol from a daily subtotal.
        query = query.add_columns(fills.symbol, func.grouping(fills.time).label("instrument")).group_by(
            func.grouping_sets(tuple_(fills.time), tuple_(fills.symbol)),
        )
    else:
        query = query.group_by(fills.time)
    # Continue to cite the latest damaged day first. Grouping sets also
    # contain undated instrument rows covering the same evidence.
    query = query.order_by(fills.time.desc().nulls_last())
    result, instruments = {}, []
    for row in (await exchange.session.execute(query)).mappings():
        values = dict(row)
        gap = values.pop("gap")
        if gap is not None:
            raise EvidenceGap(gap, start)
        if values.pop("instrument", False):
            values.pop("time")
            instruments.append(_metrics(values))
        else:
            values.pop("symbol", None)
            result[row["time"]] = values
    return result, instruments


def _metrics(row):
    return {**row, "fees": number(row["fees"]), "realized_pnl": number(row["realized_pnl"])}


async def review(exchange: AccountContext, *, start, end, by_symbol=False, **filters) -> dict:
    tomorrow = (exchange.clock() // DAY + 1) * DAY
    end = min(end, tomorrow) if end is not None else tomorrow
    start = max(0, end - 30 * DAY) if start is None else start
    if end <= start or end - start > 366 * DAY:
        raise APIError("invalid_range", "Choose a review period of up to 366 days through today")
    wallet = await exchange.session.get(Wallet, exchange.user_id)
    reset_at = wallet.reset_at if wallet else 0
    start = min(end, max(start, reset_at))
    results, instruments = {}, []
    if wallet and start < end:
        results, instruments = await _breakdown(exchange, wallet, start, end, filters, by_symbol)
    daily = []
    grant = Decimal(wallet.initial_usdt) if wallet else GRANT
    equity = [grant]
    empty = dict(fills=0, closed=0, wins=0, losses=0, fees=ZERO, realized_pnl=ZERO)
    totals = empty.copy()
    first_day = start - start % DAY if start < end else end
    for ts in range(first_day, end, DAY):
        day = results.get(ts, empty)
        for key in totals:
            if day[key] is None:
                totals[key] = None
            elif totals[key] is not None:
                totals[key] += day[key]
        equity.append(grant + totals["realized_pnl"])
        daily.append({"time": ts, **_metrics(day), "cumulative_pnl": number(totals["realized_pnl"])})
    rate = Decimal(totals["wins"]) / totals["closed"] if totals["closed"] else None
    summary = {
        **_metrics(totals),
        "win_rate": number(rate * 100) if rate is not None else None,
        "max_drawdown": number(max_drawdown(equity) * 100),
    }
    report = {"summary": summary, "start": start, "end": end, "reset_at": reset_at, "daily": daily}
    if by_symbol:
        report["instruments"] = instruments
    return report


def review_csv(report: dict) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=DAY_COLUMNS)
    writer.writeheader()
    writer.writerows(report["daily"])
    return output.getvalue()
