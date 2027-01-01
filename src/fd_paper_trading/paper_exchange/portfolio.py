"""Read models for the local wallet, open risk and paged, append-only cash history."""

import csv
import io
from decimal import Decimal

import orjson
from cachetools import TTLCache
from sqlalchemy import BigInteger, String, any_, bindparam, case, func, literal_column, or_, select, true
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by, array_agg, insert
from sqlalchemy.orm import Bundle

from ..persistence.models import User
from . import advanced, assets, copying, inbox, order_book, risk, valuation
from .catalogue import DAY
from .ledger_facts import SETTLEMENTS
from .ledger_projection import entry_record, realized_amount
from .models import Entry, EquityPoint, Holding, Trade, Wallet
from .rules import number, threshold
from .account_context import BATCH_OWNERS, AccountContext, WalletObserver
from .timed_options import RETURN_KEY


# Keep the exact entry_record contract, including legacy settlement checks,
# without hydrating the ORM identity map or decoding plans and command intents.
_OWNER = bindparam("portfolio_owner")
_PAGE_COLUMNS = (
    Bundle("entry", Entry.user_id, Entry.sequence, Entry.occurred_at, Entry.kind,
           Entry.amount, Entry.balance, Entry.fee, Entry.request_id, Entry.detail),
    Bundle("trade", Trade.id, Trade.product, Trade.symbol, Trade.side, Trade.quantity,
           Trade.entry_price, Trade.exit_price, Trade.limit_price, Trade.leverage,
           Trade.strike, Trade.expires_at, Trade.created_at, Trade.collateral),
    realized_amount(),
)
_TRADE_LINK = (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id)
_HISTORY = (select(*_PAGE_COLUMNS).select_from(Entry).outerjoin(Trade, _TRADE_LINK)
            .where(Entry.user_id == _OWNER).order_by(Entry.sequence.desc()).limit(51))


async def history(exchange: AccountContext, before: int | None = None, section="all", leader=None, symbol=None) -> dict:
    query = _HISTORY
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
    return history_page(await _history_rows(exchange, query))


async def _history_rows(exchange, query=_HISTORY):
    return (await exchange.session.execute(query, {"portfolio_owner": exchange.user_id})).all()


_recent = (select(Entry.sequence).where(Entry.user_id == Wallet.user_id)
           .order_by(Entry.sequence.desc()).limit(51).correlate(Wallet).lateral())
_RECENT_PAGES = (select(*_PAGE_COLUMNS).select_from(Wallet)
                 .join(_recent, true())
                 .join(Entry, (Entry.user_id == Wallet.user_id) & (Entry.sequence == _recent.c.sequence))
                 .outerjoin(Trade, _TRADE_LINK)
                 .where(Wallet.user_id == BATCH_OWNERS)
                 .order_by(Entry.user_id, Entry.sequence.desc()))


async def first_page_rows(db, owners):
    """Fetch only the newest 51 rows per owner, even for very long histories."""
    rows = {uid: [] for uid in owners}
    for row in await db.execute(_RECENT_PAGES, {"owners": owners}):
        rows[row.entry.user_id].append(row)
    return rows


def history_page(rows):
    entries = [entry_record(entry, trade if trade.id is not None else None, net)
               for entry, trade, net in rows[:50]]
    return {"entries": entries, "before": entries[-1]["sequence"] if len(rows) > 50 else None}


# A wallet sequence alone cannot validate history. A cancellation can change
# fields on an older trade, and ledger repairs need not advance the wallet.
# Probe the physical row versions of *both* sides of the same owner-scoped
# join. The limit precedes aggregation so even long-lived accounts stay bounded.
_VERSION = func.concat_ws(
    literal_column("':'"), Entry.sequence,
    literal_column("exchange_entries.xmin"), literal_column("exchange_entries.ctid"),
    literal_column("exchange_trades.xmin"), literal_column("exchange_trades.ctid"),
    type_=String,
).label("version")
_VERSIONED = _HISTORY.add_columns(_VERSION)
_window = _HISTORY.with_only_columns(Entry.sequence, _VERSION).subquery()
_VERSIONS = select(
    array_agg(aggregate_order_by(_window.c.version, _window.c.sequence.desc()))
).scalar_subquery().label("versions")
_CHANGES = _VERSIONED.where(Entry.sequence == any_(bindparam("changes", type_=ARRAY(BigInteger))))


class PortfolioHistory:
    """Per-venue HTTP fragments. No grants, sessions, or mutable ORM data."""

    def __init__(self):
        self.pages = TTLCache(maxsize=256, ttl=90)

    def prepare(self, wallet, now):
        key = (wallet.user_id, wallet.reset_at, now // DAY)
        return _HistoryRead(self.pages, key)


def _needs_siblings(entry):
    # realized_amount() may infer an old settlement from the whole trade
    # only if no second slice exists, including outside the displayed page.
    return entry.kind in SETTLEMENTS and (entry.detail or {}).get("realized_pnl") is None


class _HistoryRead:
    """One locked read followed by projection after the snapshot is complete."""

    def __init__(self, pages, key):
        self.pages, self.key = pages, key
        self.previous = pages.get(key, {})
        self.versions = None

    async def load(self, exchange):
        if self.versions is not None:
            missing = [v for v in self.versions[:50] if v not in self.previous]
            rows = []
            if missing:
                params = {"portfolio_owner": exchange.user_id,
                          "changes": [int(v.partition(":")[0]) for v in missing]}
                rows = (await exchange.session.execute(_CHANGES, params)).all()
            if [row.version for row in rows] == missing and not any(_needs_siblings(row.entry) for row in rows):
                return rows
            # A repair may add a sibling between the version check and this
            # read without changing the legacy settlement's own row version.
            # Fetch the entire page and its P&L together in one snapshot.
        rows = await _history_rows(exchange, _VERSIONED)
        self.versions = [row.version for row in rows]
        self.previous = {}
        return rows

    def render(self, rows):
        current = {v: self.previous[v] for v in self.versions[:50] if v in self.previous}
        legacy = False
        for entry, trade, net, version in rows[:50]:
            record = entry_record(entry, trade if trade.id is not None else None, net)
            current[version] = (record["sequence"], orjson.dumps(record))
            legacy |= _needs_siblings(entry)
        if current and not legacy and sum(len(item[1]) for item in current.values()) <= 64 * 1024:
            self.pages[self.key] = current
        else:
            self.pages.pop(self.key, None)
        # Only our own encoder's output is eligible for raw JSON insertion.
        return {"entries": [orjson.Fragment(current[v][1]) for v in self.versions[:50]],
                "before": current[self.versions[49]][0] if len(self.versions) > 50 else None}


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
    elif trade.product == "options" and RETURN_KEY not in (trade.plan or {}):
        pnl = value - trade.collateral
    return {
        "id": str(trade.id), "symbol": trade.symbol, "product": trade.product,
        "plan": trade.plan or {}, "fresh": fresh, "replaceable": advanced.replaceable(trade),
        "side": trade.side, "quantity": number(trade.quantity), "status": trade.status,
        "entry_price": number(trade.entry_price), "limit_price": number(trade.limit_price),
        "mark": number(mark), "leverage": trade.leverage, "liquidation_price": number(liquidation),
        "strike": number(trade.strike), "expires_at": trade.expires_at, "created_at": trade.created_at,
        "collateral": number(trade.collateral), "fee": number(trade.fee), "unrealized_pnl": number(pnl),
    }


_OBSERVED = (select(EquityPoint.hour)
             .where(EquityPoint.user_id == _OWNER, EquityPoint.hour == bindparam("portfolio_hour"))
             .exists().label("observed"))
# Only holdings fan out. Never multiply these rows by the ledger or the
# active order book. Keep the bounded version vector on the first row only.
_ACCOUNT = (inbox.SUMMARY.add_columns(valuation.contents(_OWNER, joined_holdings=True), _OBSERVED, Holding)
            .outerjoin(Holding, (Holding.user_id == User.id) & (Holding.quantity > 0))
            .where(User.id == _OWNER).order_by(Holding.symbol)
            .execution_options(populate_existing=True))
_ACCOUNT_WITH_VERSIONS = _ACCOUNT.add_columns(
    case((func.row_number().over(order_by=Holding.symbol) == 1, _VERSIONS)).label("versions"))
_PROBE = select(valuation.contents(_OWNER), _OBSERVED)


async def observed_portfolio(exchange: WalletObserver, *, positions_only=False, history_slot=None,
                             include_user=False, inbox_slot=None, locked: Wallet | None = None,
                             history_cache: PortfolioHistory | None = None) -> dict:
    """Initialize once and record at most one observation per hour.

    A shared wallet lock protects a consistent view while allowing concurrent
    readers. Only commands and the settlement worker can advance trading.
    """
    session = exchange.session
    # A prefetched shared lock belongs only to the current authenticated
    # transaction. The caller never supplies one across a commit or rollback.
    wallet = locked
    if wallet is None or not session.in_transaction() or wallet not in session or wallet.user_id != exchange.user_id:
        wallet = await valuation.read_wallet(exchange)
    if wallet is None:
        wallet, _ = await exchange._lock()
        await session.flush()
    now = exchange.clock()
    now -= now % exchange.tape.tick
    hour = now // 3600
    # Probe after acquiring the lock. Under READ COMMITTED a probe inside the
    # locking SELECT could miss a fill committed while waiting for that lock.
    direct = not positions_only and inbox_slot is None
    query = _ACCOUNT if direct else _PROBE
    history_read = None
    # A grant and the first order/cancellation are cheaper to project directly.
    if direct and history_cache is not None and history_slot is None and wallet.sequence >= 4:
        history_read = history_cache.prepare(wallet, now)
        if history_read.previous:
            query = _ACCOUNT_WITH_VERSIONS
    params = dict(portfolio_owner=wallet.user_id, portfolio_hour=hour)
    if direct:
        params["utc_minute"] = now // 60 % 1440
    if include_user:
        query = query.add_columns(User.email, User.is_admin, User.created_at).where(User.id == wallet.user_id)
    if inbox_slot is not None:
        query = query.add_columns(*inbox.summary_key(exchange))
    result = await session.execute(query, params)
    loaded_holdings = None
    if direct:
        rows = result.all()
        state = rows[0]
        loaded_holdings = [row.Holding for row in rows if row.Holding is not None]
    else:
        state = result.one()
    if history_read and history_read.previous:
        history_read.versions = state.versions or []
    badge = None
    if inbox_slot is not None:
        badge = inbox_slot(wallet.user_id, state.generation, state.preference, state.audible, state.alerts)
    slot = history_slot(wallet.user_id, wallet.reset_at, wallet.sequence) if history_slot and not positions_only else None
    result = await portfolio(exchange, wallet, now, positions_only=positions_only, present=state.contents,
                             cached_history=slot.get("page") if slot is not None else None,
                             history_read=history_read, loaded_holdings=loaded_holdings,
                             inbox_page=inbox.badge(state._mapping) if direct else (badge or {}).get("page"),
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
                    cached_history=None, present=None, inbox_page=None, release_snapshot=False,
                    history_read: _HistoryRead | None = None, loaded_holdings=None) -> dict:
    """Project committed balances, positions and risk without matching or writing."""
    rows = None
    if not positions_only:
        if inbox_page is None:
            inbox_page = await inbox.summary(exchange)
        if cached_history is None:
            rows = await history_read.load(exchange) if history_read else await _history_rows(exchange)
    book = await valuation.snapshot(exchange, wallet, now, present=present, loaded_holdings=loaded_holdings)
    if release_snapshot:
        # The read model is complete and our sessions keep loaded attributes.
        # Release the wallet and pool slot before pricing/formatting. Commands
        # and the once-per-hour observation still own their original transaction.
        await exchange.session.commit()
    if rows is not None:
        cached_history = history_read.render(rows) if history_read else history_page(rows)
    return project(exchange.tape.name, book, now, cached_history, inbox_page, positions_only=positions_only)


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
    net_pnl = values.equity - wallet.initial_usdt - wallet.net_flow
    result = {
        "risk": metrics, "time": now, "currency": "USDT", "equity": number(values.equity),
        "sequence": wallet.sequence, "source": source, "grant": str(wallet.initial_usdt),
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
