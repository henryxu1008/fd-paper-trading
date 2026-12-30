"""Private, price-independent reconciliation and UTC statements for the local venue."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

from sqlalchemy import BigInteger, ForeignKey, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..rate_limit import RateLimiter
from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB
from .ledger import Books, Inventory, Lot, Replay
from .models import Balance, CopyPlan, Entry, Holding, Trade, Wallet
from .rules import ACTIVE, ZERO, is_cross
from .work_queue import MAX_BACKLOG, drain, publish

PAGE = 31
FULL_INTERVAL = 3600
REFRESH = 60
_PAGE_ROWS = 512
_JOURNAL = select(Entry, Trade).outerjoin(Trade, (Trade.user_id == Entry.user_id) & (Trade.id == Entry.trade_id))


class Reconciliation(ExchangeBase):
    """One latest report per wallet. Checkpoints only advance after clean audits."""

    __tablename__ = "exchange_reconciliations"
    user_id: Mapped[UUID] = mapped_column(ForeignKey(Wallet.user_id), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger)
    checked_at: Mapped[int] = mapped_column(BigInteger)
    full_at: Mapped[int] = mapped_column(BigInteger)
    verified_sequence: Mapped[int] = mapped_column(BigInteger, default=0)
    verified_at: Mapped[int] = mapped_column(BigInteger, default=0)
    report: Mapped[dict] = mapped_column(JSONB)


class Statement(ExchangeBase):
    """Only an active booking day can change. A new day rolls the balance forward."""

    __tablename__ = "exchange_statements"
    user_id: Mapped[UUID] = mapped_column(ForeignKey(Wallet.user_id), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB)


@dataclass
class _FlatWallet:
    """Transaction-local inputs, never reused across snapshots or wallet owners."""
    wallet: Wallet
    current: Reconciliation | None
    entries: list = field(default_factory=list)
    statements: dict = field(default_factory=dict)


def _utc(ts: int):
    return datetime.fromtimestamp(ts, UTC).date()


def _readable(row: Statement) -> bool:
    """Never resume from a malformed checkpoint or send it to the client."""
    try:
        data = row.payload
        return (data["day"] == row.day.isoformat()
                and 1 <= data["first_sequence"] <= data["last_sequence"]
                and data["entries"] == data["last_sequence"] - data["first_sequence"] + 1
                and all(Decimal(data[name]).is_finite() for name in ("opening", "closing", "change", "fees", "flow"))
                and Books.restore(data["snapshot"]).snapshot() == data["snapshot"])
    except (KeyError, TypeError, ValueError, AttributeError, DecimalException):
        return False


def _inventory(uid):
    """Use identical inventory predicates for loading and proving absence."""
    funded = or_(CopyPlan.status != "STOPPED", CopyPlan.cash != 0, CopyPlan.quantity != 0, CopyPlan.cost_basis != 0)
    # Select only inventory columns. Loading the plan entity would also join
    # the community publication, outside the worker's read permissions.
    plans = select(CopyPlan.id, CopyPlan.symbol, CopyPlan.quantity, CopyPlan.cost_basis, CopyPlan.cash,
                   CopyPlan.spec["contracts"].label("contracts"))
    return (
        select(Holding).where(Holding.user_id == uid),
        select(Balance).where(Balance.user_id == uid),
        select(Trade).where(Trade.user_id == uid, Trade.status.in_(ACTIVE)),
        plans.where(CopyPlan.user_id == uid, funded),
    )


def _cash(wallet):
    return Books(wallet.available, wallet.funding, wallet.net_flow), {}


async def _actual(session, wallet):
    # Use nominal locked capital and units. No tick, mark, order advancement or fee accrual.
    actual, locks = _cash(wallet)
    holdings, balances, trades, plans = _inventory(wallet.user_id)
    for row in await session.scalars(holdings):
        actual.holdings[row.symbol] = Inventory(row.symbol, row.quantity, row.cost_basis)
        locks[row.symbol] = row.locked
    for row in await session.scalars(balances):
        actual.currencies[row.asset] = row.amount
    for row in await session.scalars(trades):
        lots = actual.orders if row.status == "PENDING" else actual.positions
        lot = lots[str(row.id)] = Lot(row.symbol, row.side, row.product, row.quantity, row.collateral)
        if row.status == "ACTIVE":
            lot.opening_fee = row.fee or ZERO
            lot.funding = Decimal((row.plan or {}).get("funding", "0"))
            lot.realized = row.realized_pnl or ZERO
            if is_cross(row):
                actual.cross_debt += Decimal(row.plan.get("cross_offset", "0"))
    for row in await session.execute(plans):
        actual.plans[str(row.id)] = Inventory(row.symbol, row.quantity, row.cost_basis, row.cash,
                                              contracts=row.contracts or {})
    return actual, locks


async def _stream_journal(session, uid, replay):
    statement = (_JOURNAL.where(Entry.user_id == uid, Entry.sequence > replay.sequence)
                 .order_by(Entry.sequence).execution_options(yield_per=512))
    stream = await session.stream(statement)
    try:
        async for batch in stream.partitions(512):
            # Read plain, eagerly loaded columns only. Keep large replays off the event loop.
            await asyncio.to_thread(replay.apply, batch)
    finally:
        await stream.close()


async def _inspect(session: AsyncSession, wallet: Wallet, previous=None, *, full=True, flat=None):
    uid = wallet.user_id
    prior = None
    if not full and "settlement" in previous.report:
        if flat:
            last = max(flat.statements.values(), key=lambda row: row.day, default=None)
        else:
            last = await session.scalar(select(Statement).where(Statement.user_id == uid)
                                        .order_by(Statement.day.desc()).limit(1))
        if (last and _readable(last) and last.payload["last_sequence"] == previous.verified_sequence
                and last.payload.get("snapshot") == previous.report["snapshot"]):
            prior = last.payload
    replay = Replay(prior, previous.verified_sequence if previous else 0, previous.report if prior else None,
                    initial_usdt=wallet.initial_usdt)
    if flat:
        replay.apply([pair for pair in flat.entries if pair[0].sequence > replay.sequence])
    else:
        await _stream_journal(session, uid, replay)
    replay.close_day()
    if prior:
        # last is the maximum day in this snapshot and its payload day was verified.
        existing = {last.day: last}
    elif flat:
        existing = flat.statements
    else:
        archived = select(Statement).where(Statement.user_id == uid)
        existing = {row.day: row for row in await session.scalars(archived)}
    if previous:
        replay.check_statements({day: row.payload for day, row in existing.items()})
    actual, locks = _cash(wallet) if flat else await _actual(session, wallet)
    report = replay.compare(wallet, actual, locks)
    return report, replay.days, existing


async def inspect_wallet(session: AsyncSession, wallet: Wallet) -> dict:
    """Full, read-only inspection for a quiescent restored DB or a repeatable read transaction."""
    previous = await session.get(Reconciliation, wallet.user_id)
    report, _, _ = await _inspect(session, wallet, previous)
    report.pop("settlement")
    return report


async def statements(session, uid, now, before=None):
    query = select(Statement).where(Statement.user_id == uid)
    if before:
        query = query.where(Statement.day < before)
    verified_at = await session.scalar(select(Reconciliation.verified_at).where(Reconciliation.user_id == uid))
    closed_before = _utc(min(verified_at or 0, now))
    rows = await session.scalars(query.order_by(Statement.day.desc()).limit(PAGE))
    return [dict(r.payload, closed=r.day < closed_before) for r in rows if _readable(r)]


class Accounting:
    """Bounded, independent from matching. Concurrent trading proceeds during long reads."""

    def __init__(self, app):
        self.app = app
        self.worker_id = uuid4()
        self.last_failures = 0
        self._locks = WeakValueDictionary()
        self._slots = asyncio.Semaphore(2)
        self._manual = RateLimiter(rate=0.5, burst=4)

    @staticmethod
    async def prefetch(session, owners):
        if not owners:
            return {}
        # Prove every inventory collection inspected by _actual is empty within
        # this same repeatable-read snapshot. Longer histories still stream.
        query = (select(Wallet, Reconciliation).outerjoin(Reconciliation)
                 .where(Wallet.user_id.in_(owners), Wallet.sequence <= _PAGE_ROWS // len(owners),
                        *(~table.exists() for table in _inventory(Wallet.user_id))))
        page = {wallet.user_id: _FlatWallet(wallet, current) for wallet, current in await session.execute(query)}
        if not page:
            return page
        entries = _JOURNAL.where(Entry.user_id.in_(page)).order_by(Entry.user_id, Entry.sequence)
        for index, pair in enumerate(await session.execute(entries.limit(_PAGE_ROWS + 1))):
            # Detect even unexpected rows beyond the claimed ledger sequence.
            # Never feed a truncated batch to Replay.
            if index == _PAGE_ROWS:
                return {}
            page[pair[0].user_id].entries.append(pair)
        saved = select(Statement).where(Statement.user_id.in_(page)).limit(_PAGE_ROWS + 1)
        for index, row in enumerate(await session.scalars(saved)):
            if index == _PAGE_ROWS:
                return {}
            page[row.user_id].statements[row.day] = row
        return page

    async def report(self, owner: UUID, *, force=False, background=False):
        if force and not self._manual.allow(owner):
            raise APIError("rate_limited", "Please wait before repeating a full reconciliation", 429)
        # Coalesce readers for a single owner without holding the wallet's matching lock.
        lock = self._locks.setdefault(owner, asyncio.Lock())
        async with lock, self._slots:
            for attempt in range(4):
                try:
                    return await self._report(owner, force, background)
                except DBAPIError as error:
                    # PostgreSQL takes a KEY SHARE lock on the FK when inserting
                    # a report/day. A wallet update since our snapshot can abort
                    # that check. Roll back and replay from a fresh snapshot.
                    if getattr(error.orig, "sqlstate", None) not in {"40001", "40P01", "23505"} or attempt == 3:
                        raise
                    await asyncio.sleep(0.02 * 2**attempt)

    async def _report(self, owner: UUID, force: bool, background: bool):
        async with self.app.state.db.session_factory.begin() as session:
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return await self.reconcile(session, owner, force=force, background=background)

    async def reconcile(self, session, owner, *, force=False, background=True, flat=None):
        """Caller owns the repeatable-read transaction and, for background work, its queue receipt."""
        state = self.app.state
        if flat:
            if flat.wallet.user_id != owner or flat.wallet not in session:
                raise ValueError("Invalid reconciliation snapshot")
            wallet, current = flat.wallet, flat.current
        else:
            query = select(Wallet, Reconciliation).outerjoin(Reconciliation).where(Wallet.user_id == owner)
            wallet, current = (await session.execute(query)).one_or_none() or (None, None)
        now = state.exchange_clock()
        if wallet is None:
            return dict(ok=True, issue_count=0, sequence=0, checked_at=now, checks=[], issues=[],
                        source=state.exchange_tape.name, snapshot=Books().snapshot(), days=[])
        # A checkpoint tied to another capital baseline cannot attest the first receipt.
        full = (force or not current or current.report.get("settlement", {}).get("initial_usdt") != wallet.initial_usdt
                or not 0 <= now - current.full_at < FULL_INTERVAL
                or _utc(current.checked_at) != _utc(now) or current.sequence > wallet.sequence)
        if full or current.sequence != wallet.sequence or now - current.checked_at >= REFRESH:
            full = full or not current.report["ok"]
            result, days, existing = await _inspect(session, wallet, current, full=full, flat=flat)
            if not result["ok"] and not full:
                # Recover source sequences for holdings or orders before the checkpoint.
                result, days, existing = await _inspect(session, wallet, current, flat=flat)
                full = True
            if not current:
                current = Reconciliation(user_id=owner)
                session.add(current)
            current.sequence, current.checked_at = wallet.sequence, now
            if full:
                current.full_at = now
            current.report = result
            if result["ok"]:
                current.verified_sequence, current.verified_at = wallet.sequence, now
                for day, payload in days.items():
                    if day not in existing:
                        session.add(Statement(user_id=owner, day=day, payload=payload))
                    elif existing[day].payload != payload:
                        existing[day].payload = payload
                if not flat:
                    await session.flush()
        if not background:
            public = {k: v for k, v in current.report.items() if k != "settlement"}
            return {**public, "checked_at": current.checked_at, "source": state.exchange_tape.name,
                    "days": await statements(session, owner, now)}

    async def sweep(self):
        state = self.app.state
        # Refill below half full. The leader checks every two seconds even
        # when independent consumers empty an entire page between ticks.
        accepted = await publish(state, low_water=MAX_BACKLOG // 2)
        self.last_failures = 0
        if state.accounting_worker:
            return accepted
        processed, self.last_failures = await drain(state, limit=MAX_BACKLOG, seconds=1.5)
        return processed
