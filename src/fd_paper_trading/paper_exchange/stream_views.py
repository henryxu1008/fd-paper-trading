"""One committed, non-locking snapshot per bounded group of private sockets."""
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import Integer, bindparam, select, text

from ..persistence.models import User
from . import assets, copying, inbox, portfolio, valuation
from .account_context import BATCH_OWNERS
from .models import Balance, CopyPlan, EquityPoint, Holding, Trade, Wallet


_observed = select(EquityPoint.hour).where(EquityPoint.user_id == Wallet.user_id,
                                          EquityPoint.hour == bindparam("hour"))
_WALLETS = (
    select(Wallet, User.email, User.created_at, User.is_admin, valuation.contents(Wallet.user_id),
           _observed.exists().label("observed"),
           *inbox.key_columns(Wallet.user_id, bindparam("utc_minute", type_=Integer)))
    .join(User, User.id == Wallet.user_id).where(Wallet.user_id == BATCH_OWNERS)
)
_TRADES = valuation.trade_query(BATCH_OWNERS).order_by(Trade.created_at, Trade.id)
_HOLDINGS = valuation.holding_query(BATCH_OWNERS).order_by(Holding.symbol)
_PLANS = copying.active_query(BATCH_OWNERS).order_by(CopyPlan.started_at, CopyPlan.leader)
_BALANCES = assets.balance_query(BATCH_OWNERS).order_by(Balance.asset)


async def _sections(db, rows, field, query):
    """Reuse the single-user predicates, restricted to owners of this section."""
    owners = [uid for uid, row in rows.items() if getattr(row.contents, field)]
    sections = defaultdict(list)
    if owners:
        for item in await db.scalars(query, {"owners": owners}):
            sections[item.user_id].append(item)
    return sections


@dataclass
class _View:
    row: object
    book: valuation.Snapshot
    balances: list[Balance]
    page: dict
    badge: dict
    history_rows: list | None
    summary: object

    def project(self, tape, now):
        # Format outside the transaction. A corrupt historic row in one
        # wallet must not abort the other projections or poison their caches.
        if "page" not in self.page:
            self.page["page"] = portfolio.history_page(self.history_rows)
        if "page" not in self.badge:
            self.badge["page"] = inbox.badge(self.summary)
        book = self.book
        book.currencies.extend(assets.currency_values(self.balances))
        symbols = {item.symbol for items in (book.holdings, book.trades, book.plans) for item in items}
        book.frames.update((symbol, tape.frame(symbol, now)) for symbol in symbols)
        result = portfolio.project(tape.name, book, now, self.page["page"], self.badge["page"])
        result["user"] = dict(id=str(book.wallet.user_id), email=self.row.email, is_admin=self.row.is_admin,
                              created_at=self.row.created_at.isoformat())
        return result


async def frames(state, requests, history_slot, inbox_slot):
    """Queries never take wallet locks or advance a wallet or a simulation clock."""
    groups = defaultdict(set)
    tick = state.exchange_tape.tick
    for uid, second in requests:
        groups[second - second % tick].add(uid)
    results = {}
    for now, owners in groups.items():
        async with state.db.session_factory.begin() as db:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            views = await _snapshot(db, state, owners, now, history_slot, inbox_slot)
        for uid, view in views.items():
            try:
                results[uid, now] = view.project(state.exchange_tape, now)
                if not view.row.observed and (bus := getattr(state, "replication", None)):
                    bus.unobserved(uid)
            except Exception as exc:
                # async-batcher re-raises each exception only for its original
                # caller. SQL and cancellation errors abort the shared read.
                results[uid, now] = exc
    return [results.get((uid, second - second % tick)) for uid, second in requests]


async def _snapshot(db, state, owners, now, history_slot, inbox_slot):
    params = dict(owners=list(owners), hour=now // 3600, utc_minute=now // 60 % 1440)
    # A writer still owns enrollment and its first equity point each hour.
    # Replicas never create either and can read an existing wallet at any time.
    replica = getattr(state, "exchange_replica", False)
    rows = {r.Wallet.user_id: r for r in await db.execute(_WALLETS, params) if r.observed or replica}
    active = await _sections(db, rows, "trades", _TRADES)
    positions = await _sections(db, rows, "holdings", _HOLDINGS)
    plans = await _sections(db, rows, "plans", _PLANS)
    balances = await _sections(db, rows, "currencies", _BALANCES)
    pages = {uid: history_slot(uid, row.Wallet.reset_at, row.Wallet.sequence) for uid, row in rows.items()}
    badges = {uid: inbox_slot(uid, row.generation, row.preference, row.audible, row.alerts)
              for uid, row in rows.items()}
    missing = [uid for uid, page in pages.items() if "page" not in page]
    history = await portfolio.first_page_rows(db, missing) if missing else {}
    missing = [uid for uid, badge in badges.items() if "page" not in badge]
    summaries = await inbox.summary_rows(db, missing, now) if missing else {}
    views = {}
    for uid, row in rows.items():
        book = valuation.Snapshot(row.Wallet, active[uid], positions[uid], plans[uid], [], {})
        views[uid] = _View(row, book, balances[uid], pages[uid], badges[uid], history.get(uid), summaries.get(uid))
    return views
