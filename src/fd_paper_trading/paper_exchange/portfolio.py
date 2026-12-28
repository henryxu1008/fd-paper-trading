"""Read models for the local wallet, open risk and paged, append-only cash history."""

import csv
import io
from decimal import Decimal

from sqlalchemy import or_, select, true
from sqlalchemy.dialects.postgresql import insert

from ..persistence.models import User
from . import assets, copying, inbox, order_book, risk, valuation
from .catalogue import DAY, GRANT
from .ledger_projection import entry_record, realized_amount
from .models import Entry, EquityPoint, Trade, Wallet
from .rules import number, threshold
from .account_context import AccountContext, WalletObserver


async def history(exchange: AccountContext, before: int | None = None, section="all", leader=None, symbol=None) -> dict:
    query = (
        select(Entry, Trade, realized_amount())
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
    return history_page(rows)


async def first_page_rows(db, owners):
    """Fetch only the newest 51 rows per owner, even for very long histories."""
    recent = (select(Entry.sequence).where(Entry.user_id == Wallet.user_id)
              .order_by(Entry.sequence.desc()).limit(51).correlate(Wallet).lateral())
    query = (select(Entry, Trade, realized_amount()).select_from(Wallet)
             .join(recent, true())
             .join(Entry, (Entry.user_id == Wallet.user_id) & (Entry.sequence == recent.c.sequence))
             .outerjoin(Trade, (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id))
             .where(Wallet.user_id.in_(owners)).order_by(Entry.user_id, Entry.sequence.desc()))
    rows = {uid: [] for uid in owners}
    for row in await db.execute(query):
        rows[row.Entry.user_id].append(row)
    return rows


def history_page(rows):
    entries = [entry_record(*row) for row in rows[:50]]
    return {"entries": entries, "before": entries[-1]["sequence"] if len(rows) > 50 else None}


async def export_csv(exchange: AccountContext, section: str, leader: str | None, symbol: str | None):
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


async def performance(exchange: AccountContext) -> list[dict]:
    wallet = await exchange.session.get(Wallet, exchange.user_id)
    if not wallet:
        return []
    since = max(wallet.reset_at, exchange.clock() - 30 * DAY)
    points = await exchange.session.scalars(
        select(EquityPoint).where(EquityPoint.user_id == wallet.user_id, EquityPoint.at >= since)
        .order_by(EquityPoint.hour)
    )
    return [{"time": p.at, "equity": number(p.equity), "pnl": number(p.pnl)} for p in points]


def _active(trade: Trade, mark: Decimal, fresh: bool, value: Decimal) -> dict:
    liquidation, pnl = None, None
    if trade.product == "futures" and trade.status == "ACTIVE":
        liquidation = threshold(trade)
        pnl = value - trade.collateral + Decimal((trade.plan or {}).get("cross_offset", "0"))
    elif trade.product == "options":
        pnl = value - trade.collateral
    return {
        "id": str(trade.id), "symbol": trade.symbol, "product": trade.product,
        "plan": trade.plan or {}, "fresh": fresh,
        "side": trade.side, "quantity": number(trade.quantity), "status": trade.status,
        "entry_price": number(trade.entry_price), "limit_price": number(trade.limit_price),
        "mark": number(mark), "leverage": trade.leverage, "liquidation_price": number(liquidation),
        "strike": number(trade.strike), "expires_at": trade.expires_at, "created_at": trade.created_at,
        "collateral": number(trade.collateral), "fee": number(trade.fee), "unrealized_pnl": number(pnl),
    }


async def observed_portfolio(exchange: WalletObserver, *, positions_only=False, history_slot=None,
                             include_user=False, inbox_slot=None) -> dict:
    """Initialize once and record at most one observation per hour.

    A shared wallet lock protects a consistent view while allowing concurrent
    readers. Only commands and the settlement worker can advance trading.
    """
    session = exchange.session
    wallet = await valuation.read_wallet(exchange)
    if wallet is None:
        wallet, _ = await exchange._lock()
        await session.flush()
    now = exchange.clock()
    now -= now % exchange.tape.tick
    hour = now // 3600
    # Probe after acquiring the lock. Under READ COMMITTED a probe inside the
    # locking SELECT could miss a fill committed while waiting for that lock.
    observed = select(EquityPoint.hour).where(EquityPoint.user_id == wallet.user_id, EquityPoint.hour == hour)
    query = select(valuation.contents(wallet.user_id), observed.exists().label("observed"))
    if include_user:
        query = query.add_columns(User.email, User.is_admin, User.created_at).where(User.id == wallet.user_id)
    if inbox_slot is not None:
        query = query.add_columns(*inbox.summary_key(exchange))
    state = (await session.execute(query)).one()
    badge = None
    if inbox_slot is not None:
        badge = inbox_slot(wallet.user_id, state.generation, state.preference, state.audible, state.alerts)
    slot = history_slot(wallet.user_id, wallet.reset_at, wallet.sequence) if history_slot and not positions_only else None
    result = await portfolio(exchange, wallet, now, positions_only=positions_only, present=state.contents,
                             history_page=slot.get("page") if slot is not None else None,
                             inbox_page=badge.get("page") if badge is not None else None,
                             release_snapshot=bool(state.observed))
    if include_user:
        result["user"] = {"is_admin": state.is_admin, "id": str(wallet.user_id),
                          "email": state.email, "created_at": state.created_at.isoformat()}
    if not state.observed:
        await session.execute(insert(EquityPoint).values(
            user_id=wallet.user_id, hour=hour, at=now, equity=Decimal(result["equity"]), pnl=Decimal(result["pnl"]),
        ).on_conflict_do_nothing())
        await session.commit()
    if badge is not None:
        badge.setdefault("page", result["inbox"])
    if slot is not None:
        slot.setdefault("page", result["history"])
    return result


async def portfolio(exchange: AccountContext, wallet: Wallet, now: int, *, positions_only=False,
                    history_page=None, present=None, inbox_page=None, release_snapshot=False) -> dict:
    """Project committed balances, positions and risk without matching or writing."""
    if not positions_only:
        if inbox_page is None:
            inbox_page = await inbox.summary(exchange)
        if history_page is None:
            history_page = await history(exchange)
    book = await valuation.snapshot(exchange, wallet, now, present=present)
    if release_snapshot:
        # The read model is complete and our sessions keep loaded attributes.
        # Release the wallet and pool slot before pricing/formatting. Commands
        # and the once-per-hour observation still own their original transaction.
        await exchange.session.commit()
    return project(exchange.tape.name, book, now, history_page, inbox_page, positions_only=positions_only)


def project(source, book, now, history_page, inbox_page, *, positions_only=False):
    """Format one complete valuation without depending on a session or socket."""
    wallet = book.wallet
    values = valuation.evaluate(book)
    metrics = risk.summary(book, wallet, book.trades, now, values=values.trades)
    positions, active = [], []
    for holding in book.holdings:
        mark = values.marks[holding.symbol]
        value = values.holdings[holding.symbol]
        positions.append({
            "symbol": holding.symbol, "quantity": number(holding.quantity),
            "available": number(holding.quantity - holding.locked), "avg_price": number(holding.avg_price),
            "mark": number(mark), "value": number(value), "unrealized_pnl": number(value - holding.cost_basis),
            "cost_basis": number(holding.cost_basis),
        })
    for trade in reversed(book.trades):
        frame = book.frames[trade.symbol]
        item = _active(trade, frame.mark, frame.usable(now), values.trades[trade.id])
        if trade.product == "futures":
            item.update(risk.position(trade, metrics))
        active.append(item)
    net_pnl = values.equity - GRANT - wallet.net_flow
    result = {
        "risk": metrics, "time": now, "currency": "USDT", "equity": number(values.equity),
        "sequence": wallet.sequence, "source": source,
        **{key: number(value) for key, value in values.buckets.items()},
        "currencies": book.currencies, "net_flow": number(wallet.net_flow),
        "pnl": number(net_pnl), "reset_at": wallet.reset_at,
        "holdings": positions, "active": active,
    }
    if not positions_only:
        result["matching"] = order_book.project(book, now, source)
        result["copies"] = [copying.summary(p, book.frames[p.symbol]) for p in book.plans]
        result["inbox"] = inbox_page
        result["history"] = history_page
    return result
