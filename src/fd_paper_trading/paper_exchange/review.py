"""Owner-scoped order lifecycles and daily realized results, projected from the paper ledger."""

import csv
import io
import re
from decimal import Decimal, localcontext

from sqlalchemy import Numeric, String, case, cast, func, select
from sqlalchemy.orm import aliased

from ..errors import APIError
from ..strategy.run_stats import max_drawdown
from .catalogue import DAY, GRANT
from .ledger_facts import CASH_PATTERN, COPY_FILLS, FILLS, ORDER_FILLS, PRICE_STEP, SETTLEMENTS
from .ledger_projection import entry_record, ledger_events, order_links, order_status
from .models import Entry, Trade, Wallet
from .rules import ZERO, number
from .account_context import AccountContext

PAGE_SIZE = 30
LEGACY_SETTLEMENTS = ("SELL", "CLOSED", "LIQUIDATED", "EXPIRED")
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
    settled = set()
    async for order_id, status, entry, trade in rows:
        if entries and order_id != current:
            yield {**_order(current, state, entries), "plan": plan}
            entries, plan = [], None
            settled.clear()
        current, state = order_id, status
        if trade and not (trade.plan or {}).get("parent_id"):
            plan = trade.plan
        record = entry_record(entry, trade)
        if trade and entry.kind in SETTLEMENTS:
            # entry_record can supply a legacy trade-level fallback. An order
            # with previous partial exits cannot use it as a single-fill P&L.
            if (entry.detail or {}).get("realized_pnl") is None:
                record["realized_pnl"] = (
                    number(trade.realized_pnl) if entry.kind in LEGACY_SETTLEMENTS and trade.id not in settled else None
                )
            settled.add(trade.id)
        entries.append(record)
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


def realized_amount(*, checked=False):
    # Event amounts already include assigned fees, funding and option premium.
    # Trade.realized_pnl is cumulative and is only a fallback for legacy fills.
    raw = Entry.detail["realized_pnl"].astext
    legacy = Entry.kind.in_(LEGACY_SETTLEMENTS)
    if not checked:
        # Risk control and journal consumers retain their strict cast.
        return func.coalesce(cast(raw, Numeric), case((legacy, Trade.realized_pnl)))
    # A completed trade with earlier slices has cumulative P&L. Substituting it
    # on its final fill would double-count earlier settlements, even when
    # those slices fall outside the selected period.
    other = aliased(Entry)
    multiple = select(other.sequence).where(
        other.user_id == Entry.user_id, other.trade_id == Entry.trade_id,
        other.sequence != Entry.sequence, other.kind.in_(SETTLEMENTS),
    ).exists()
    return case(
        (Entry.kind.not_in(SETTLEMENTS), None),
        (raw.regexp_match(CASH_PATTERN), cast(raw, Numeric)),
        (raw.is_(None) & legacy & ~multiple & cast(Trade.realized_pnl, String).regexp_match(CASH_PATTERN),
         Trade.realized_pnl),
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
    realized = realized_amount(checked=True)
    day = Entry.occurred_at // DAY * DAY
    fills = ledger_events(
        exchange, day.label("time"), Entry.sequence, Entry.kind, Entry.fee, realized.label("net"), **filters,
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
    ).group_by(fills.time).order_by(fills.time.desc())
    result = {}
    for row in (await exchange.session.execute(query)).mappings():
        values = dict(row)
        gap = values.pop("gap")
        if gap is not None:
            raise EvidenceGap(gap, start)
        result[row["time"]] = values
    return result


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
            if day[key] is None:
                totals[key] = None
            elif totals[key] is not None:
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
