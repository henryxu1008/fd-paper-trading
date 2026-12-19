"""Read models for the local wallet, open risk and paged, append-only cash history."""

from decimal import Decimal

from sqlalchemy import select

from .catalogue import PAIRS
from .models import Entry, Holding, Trade
from .rules import ZERO, cash, futures_value, number, option_payout, threshold
from .service import Exchange


async def history(exchange: Exchange, before: int | None = None) -> dict:
    query = (
        select(Entry, Trade)
        .outerjoin(Trade, (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id))
        .where(Entry.user_id == exchange.user_id)
    )
    if before is not None:
        query = query.where(Entry.sequence < before)
    rows = (await exchange.session.execute(query.order_by(Entry.sequence.desc()).limit(51))).all()
    entries = []
    for entry, trade in rows[:50]:
        record = {
            "sequence": entry.sequence, "time": entry.occurred_at, "kind": entry.kind,
            "amount": number(entry.amount), "balance": number(entry.balance),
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
                fee=number(entry.fee), limit_price=number(trade.limit_price), leverage=trade.leverage,
                strike=number(trade.strike), expires_at=trade.expires_at, created_at=trade.created_at,
                entry_price=None if entry.kind in ("HOLD", "CANCEL") else number(trade.entry_price),
                collateral=number(trade.collateral) if trade.product != "spot" else None,
            )
        record.update(entry.detail or {})
        entries.append(record)
    return {"entries": entries, "before": entries[-1]["sequence"] if len(rows) > 50 else None}


def _active(trade: Trade, mark: Decimal, fresh: bool) -> tuple[dict, Decimal]:
    value = trade.collateral
    liquidation, pnl = None, None
    if trade.product == "futures" and trade.status == "ACTIVE":
        value = futures_value(trade, mark)
        liquidation = threshold(trade)
        pnl = value - trade.collateral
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


async def portfolio(exchange: Exchange) -> dict:
    wallet, now, trades = await exchange.synchronize()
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
        active.append(item)
        if trade.status == "PENDING":
            reserved += value
        elif trade.product == "futures":
            futures += value
        else:
            options += value
    result = {
        "time": now, "currency": "USDT", "available": number(wallet.available),
        "sequence": wallet.sequence, "source": exchange.tape.name,
        "reserved": number(reserved), "spot": number(spot_value), "futures": number(futures),
        "options": number(options), "equity": number(wallet.available + reserved + spot_value + futures + options),
        "holdings": positions, "active": active, "history": await history(exchange),
    }
    await exchange.session.commit()
    return result
