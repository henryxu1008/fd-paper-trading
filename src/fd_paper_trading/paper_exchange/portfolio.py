"""Read models for the local wallet, open risk and paged, append-only cash history."""

import csv
import io
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from . import assets, copying, inbox, risk
from .catalogue import DAY, GRANT, PAIRS
from .models import Entry, EquityPoint, Holding, Trade, Wallet
from .rules import ZERO, cash, futures_value, number, option_payout, threshold
from .service import ACTIVE, Exchange


def entry_record(entry: Entry, trade: Trade | None) -> dict:
    """Use immutable execution facts, falling back to the trade for older entries."""
    record = {
        "sequence": entry.sequence, "time": entry.occurred_at, "kind": entry.kind,
        "amount": number(entry.amount), "balance": number(entry.balance),
        "fee": number(entry.fee),
        "request_id": str(entry.request_id) if entry.request_id else None,
    }
    if trade:
        final = entry.kind in ("CLOSED", "EXPIRED", "LIQUIDATED")
        price = trade.exit_price if final else trade.entry_price
        if entry.kind in ("HOLD", "CANCEL"):
            price = trade.limit_price
        record.update(
            id=str(trade.id), product=trade.product, symbol=trade.symbol, side=trade.side,
            quantity=number(trade.quantity), price=number(price),
            realized_pnl=number(trade.realized_pnl) if final or entry.kind == "SELL" else None,
            limit_price=number(trade.limit_price), leverage=trade.leverage,
            strike=number(trade.strike), expires_at=trade.expires_at, created_at=trade.created_at,
            entry_price=None if entry.kind in ("HOLD", "CANCEL") else number(trade.entry_price),
            collateral=number(trade.collateral) if trade.product != "spot" else None,
        )
    record.update(entry.detail or {})
    return record


async def history(exchange: Exchange, before: int | None = None, section="all", leader=None, symbol=None) -> dict:
    query = (
        select(Entry, Trade)
        .outerjoin(Trade, (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id))
        .where(Entry.user_id == exchange.user_id)
    )
    if before is not None:
        query = query.where(Entry.sequence < before)
    conversion = Entry.detail["from_asset"].astext.is_not(None)
    if section == "assets":
        query = query.where(or_(Entry.kind.in_(assets.CASH_EVENTS), conversion))
    if section == "trading":
        query = query.where(Entry.trade_id.is_not(None), ~conversion)
    if section == "copy":
        query = query.where(Entry.kind.startswith("COPY_"))
    if leader:
        query = query.where(Entry.detail["leader"].astext == leader)
    if symbol:
        query = query.where(or_(Trade.symbol == symbol, Entry.detail["symbol"].astext == symbol))
    rows = (await exchange.session.execute(query.order_by(Entry.sequence.desc()).limit(51))).all()
    entries = [entry_record(entry, trade) for entry, trade in rows[:50]]
    return {"entries": entries, "before": entries[-1]["sequence"] if len(rows) > 50 else None}


async def export_csv(exchange: Exchange, section: str, leader: str | None, symbol: str | None):
    # Use the very same owner-scoped keyset query as the UI. The cursor excludes
    # entries appended after the first page without materializing the full ledger.
    output = io.StringIO(newline="")
    columns = ("sequence", "time", "kind", "symbol", "product", "side", "quantity", "price", "fee",
               "realized_pnl", "amount", "balance", "funding_change", "funding_balance", "from_asset",
               "sent", "to_asset", "received", "leader", "copy_id", "copy_change", "copy_cash", "reason",
               "budget", "plan_pnl", "flow", "id", "request_id", "administrative", "adjustment_id",
               "origin", "template", "alias", "reward")
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    before = None
    while True:
        page = await history(exchange, before, section, leader, symbol)
        writer.writerows(page["entries"])
        yield output.getvalue()
        output.seek(0)
        output.truncate()
        before = page["before"]
        if before is None:
            break


async def performance(exchange: Exchange) -> list[dict]:
    wallet = await exchange.session.get(Wallet, exchange.user_id)
    if not wallet:
        return []
    since = max(wallet.reset_at, exchange.clock() - 30 * DAY)
    points = await exchange.session.scalars(
        select(EquityPoint).where(EquityPoint.user_id == wallet.user_id, EquityPoint.at >= since)
        .order_by(EquityPoint.hour)
    )
    return [{"time": p.at, "equity": number(p.equity), "pnl": number(p.pnl)} for p in points]


def _active(trade: Trade, mark: Decimal, fresh: bool) -> tuple[dict, Decimal]:
    value = trade.collateral
    liquidation, pnl = None, None
    if trade.product == "futures" and trade.status == "ACTIVE":
        value = futures_value(trade, mark)
        liquidation = threshold(trade)
        pnl = value - trade.collateral + Decimal((trade.plan or {}).get("cross_offset", "0"))
    elif trade.product == "options":
        # Intrinsic value only, without estimating a secondary-market resale premium.
        value = option_payout(trade, mark)
        pnl = value - trade.collateral
    return {
        "id": str(trade.id), "symbol": trade.symbol, "product": trade.product,
        "plan": trade.plan or {}, "fresh": fresh,
        "side": trade.side, "quantity": number(trade.quantity), "status": trade.status,
        "entry_price": number(trade.entry_price), "limit_price": number(trade.limit_price),
        "mark": number(mark), "leverage": trade.leverage, "liquidation_price": number(liquidation),
        "strike": number(trade.strike), "expires_at": trade.expires_at, "created_at": trade.created_at,
        "collateral": number(trade.collateral), "fee": number(trade.fee), "unrealized_pnl": number(pnl),
    }, value


async def observed_portfolio(exchange: Exchange) -> dict:
    """Initialize once and record at most one observation per hour.

    A shared wallet lock protects a consistent view while allowing concurrent
    readers. Only commands and the settlement worker can advance trading.
    """
    session = exchange.session
    wallet = await session.get(Wallet, exchange.user_id, with_for_update={"read": True}, populate_existing=True)
    if wallet is None:
        wallet, _ = await exchange._lock()
        await session.flush()
    now = exchange.clock()
    now -= now % exchange.tape.tick
    result = await portfolio(exchange, wallet, now)
    hour = now // 3600
    if await session.get(EquityPoint, (wallet.user_id, hour)) is None:
        await session.execute(insert(EquityPoint).values(
            user_id=wallet.user_id, hour=hour, at=now, equity=Decimal(result["equity"]), pnl=Decimal(result["pnl"]),
        ).on_conflict_do_nothing())
    await session.commit()
    return result


async def portfolio(exchange: Exchange, wallet: Wallet, now: int) -> dict:
    """Project committed balances, positions and risk without matching or writing."""
    trades = list(await exchange.session.scalars(
        select(Trade).where(Trade.user_id == exchange.user_id, Trade.status.in_(ACTIVE))
        .order_by(Trade.created_at, Trade.id)
    ))
    metrics = risk.summary(exchange, wallet, trades, now)
    holdings = (await exchange.session.scalars(
        select(Holding).where(Holding.user_id == exchange.user_id, Holding.quantity > 0)
        .order_by(Holding.symbol)
    )).all()
    positions, active = [], []
    spot_value, reserved, futures, options = ZERO, ZERO, ZERO, ZERO
    for holding in holdings:
        pair = PAIRS[holding.symbol]
        mark = exchange.frame(holding.symbol, now).mark
        value = cash(holding.quantity * mark / pair.quote_per_usdt)
        spot_value += value
        positions.append({
            "symbol": holding.symbol, "quantity": number(holding.quantity),
            "available": number(holding.quantity - holding.locked), "avg_price": number(holding.avg_price),
            "mark": number(mark), "value": number(value), "unrealized_pnl": number(value - holding.cost_basis),
            "cost_basis": number(holding.cost_basis),
        })
    for trade in reversed(trades):
        frame = exchange.frame(trade.symbol, now)
        item, value = _active(trade, frame.mark, frame.tradable)
        if trade.product == "futures":
            item.update(risk.position(trade, metrics))
        active.append(item)
        if trade.status == "PENDING":
            reserved += value
        elif trade.product == "futures":
            futures += value
        else:
            options += value
    plans = [copying.summary(p, exchange.frame(p.symbol, now)) for p in await copying.active(exchange)]
    copies = sum((Decimal(p["equity"]) for p in plans), ZERO)
    currencies = await assets.balances(exchange)
    converted = sum((Decimal(row["value"]) for row in currencies), ZERO)
    equity = wallet.available + reserved + spot_value + futures + options + wallet.funding + converted + copies
    net_pnl = equity - GRANT - wallet.net_flow
    return {
        "risk": metrics, "time": now, "currency": "USDT", "available": number(wallet.available),
        "sequence": wallet.sequence, "source": exchange.tape.name,
        "reserved": number(reserved), "spot": number(spot_value), "futures": number(futures),
        "options": number(options), "equity": number(equity), "copy_value": number(copies),
        "copies": plans, "currencies": currencies, "converted": number(converted),
        "funding_account": number(wallet.funding), "net_flow": number(wallet.net_flow),
        "pnl": number(net_pnl), "reset_at": wallet.reset_at,
        "inbox": await inbox.summary(exchange),
        "holdings": positions, "active": active, "history": await history(exchange),
    }
