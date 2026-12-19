"""Private, price-independent reconciliation and UTC statements for the local venue."""

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException
from uuid import UUID
from weakref import WeakValueDictionary

from sqlalchemy import BigInteger, ForeignKey, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..api.errors import APIError
from ..execution.service import RateLimiter
from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB
from .catalogue import DAY
from .ledger import Books, Inventory, Lot, Replay
from .models import Balance, CopyPlan, Entry, Holding, Trade, Wallet
from .rules import ACTIVE

log = logging.getLogger(__name__)
PAGE = 31
FULL_INTERVAL = 3600
REFRESH = 60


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


async def _actual(session, wallet):
    # Use nominal locked capital and units. No tick, mark, order advancement or fee accrual.
    uid = wallet.user_id
    actual = Books(wallet.available, wallet.funding, wallet.net_flow)
    locks = {}
    for row in await session.scalars(select(Holding).where(Holding.user_id == uid)):
        actual.holdings[row.symbol] = Inventory(row.symbol, row.quantity, row.cost_basis)
        locks[row.symbol] = row.locked
    for row in await session.scalars(select(Balance).where(Balance.user_id == uid)):
        actual.currencies[row.asset] = row.amount
    for row in await session.scalars(select(Trade).where(Trade.user_id == uid, Trade.status.in_(ACTIVE))):
        lots = actual.orders if row.status == "PENDING" else actual.positions
        lots[str(row.id)] = Lot(row.symbol, row.side, row.product, row.quantity, row.collateral)
    funded = or_(CopyPlan.status != "STOPPED", CopyPlan.cash != 0, CopyPlan.quantity != 0, CopyPlan.cost_basis != 0)
    for row in await session.scalars(select(CopyPlan).where(CopyPlan.user_id == uid, funded)):
        actual.plans[str(row.id)] = Inventory(row.symbol, row.quantity, row.cost_basis, row.cash)
    return actual, locks


async def _inspect(session: AsyncSession, wallet: Wallet, previous=None, *, full=True):
    uid = wallet.user_id
    prior = None
    if not full:
        last = await session.scalar(select(Statement).where(Statement.user_id == uid)
                                    .order_by(Statement.day.desc()).limit(1))
        if (last and _readable(last) and last.payload["last_sequence"] == previous.verified_sequence
                and last.payload.get("snapshot") == previous.report["snapshot"]):
            prior = last.payload
    replay = Replay(prior, previous.verified_sequence if previous else 0)
    statement = (select(Entry, Trade)
                 .outerjoin(Trade, (Trade.user_id == Entry.user_id) & (Trade.id == Entry.trade_id))
                 .where(Entry.user_id == uid, Entry.sequence > replay.sequence)
                 .order_by(Entry.sequence).execution_options(yield_per=512))
    stream = await session.stream(statement)
    try:
        async for batch in stream.partitions(512):
            # Read plain, eagerly loaded columns only. Keep large replays off the event loop.
            await asyncio.to_thread(replay.apply, batch)
    finally:
        await stream.close()
    replay.close_day()
    archived = select(Statement).where(Statement.user_id == uid)
    if prior:
        archived = archived.where(Statement.day >= date.fromisoformat(prior["day"]))
    existing = {row.day: row for row in await session.scalars(archived)}
    if previous:
        replay.check_statements({day: row.payload for day, row in existing.items()})
    actual, locks = await _actual(session, wallet)
    report = replay.compare(wallet, actual, locks)
    return report, replay.days, existing


async def inspect_wallet(session: AsyncSession, wallet: Wallet) -> dict:
    """Full, read-only inspection for a quiescent restored DB or a repeatable read transaction."""
    previous = await session.get(Reconciliation, wallet.user_id)
    report, _, _ = await _inspect(session, wallet, previous)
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
        self.task: asyncio.Task | None = None
        self._locks = WeakValueDictionary()
        self._slots = asyncio.Semaphore(2)
        self._manual = RateLimiter(rate=0.5, burst=4)

    def start(self):
        self.task = asyncio.create_task(self._run(), name="exchange-accounting")

    async def stop(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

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
                    if getattr(error.orig, "sqlstate", None) not in {"40001", "40P01"} or attempt == 3:
                        raise
                    await asyncio.sleep(0.02 * 2**attempt)

    async def _report(self, owner: UUID, force: bool, background: bool):
        state = self.app.state
        async with state.db.session_factory.begin() as session:
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            wallet = await session.get(Wallet, owner)
            now = state.exchange_clock()
            if wallet is None:
                return dict(ok=True, issue_count=0, sequence=0, checked_at=now, checks=[], issues=[],
                            source=state.exchange_tape.name, snapshot=Books().snapshot(), days=[])
            current = await session.get(Reconciliation, owner)
            full = (force or not current or not 0 <= now - current.full_at < FULL_INTERVAL
                    or _utc(current.checked_at) != _utc(now) or current.sequence > wallet.sequence)
            if full or current.sequence != wallet.sequence or now - current.checked_at >= REFRESH:
                full = full or not current.report["ok"]
                result, days, existing = await _inspect(session, wallet, current, full=full)
                if not result["ok"] and not full:
                    # Recover source sequences for holdings or orders before the checkpoint.
                    result, days, existing = await _inspect(session, wallet, current)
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
                    await session.flush()
            if not background:
                return {**current.report, "checked_at": current.checked_at, "source": state.exchange_tape.name,
                        "days": await statements(session, owner, now)}

    async def sweep(self):
        state = self.app.state
        now = state.exchange_clock()
        r = Reconciliation
        due = (select(Wallet.user_id).outerjoin(r, r.user_id == Wallet.user_id)
               .where(or_(r.user_id.is_(None), r.sequence != Wallet.sequence,
                          r.checked_at < now - now % DAY, r.checked_at <= now - REFRESH,
                          r.checked_at > now))
               .order_by(r.checked_at.asc().nulls_first(), Wallet.user_id).limit(20))
        async with state.db.session_factory() as session:
            owners = (await session.scalars(due)).all()
        for owner in owners:
            try:
                await self.report(owner, background=True)
            except Exception:
                log.exception("Could not reconcile a practice wallet")
        return len(owners)

    async def _run(self):
        while True:
            try:
                await self.sweep()
            except Exception:
                log.exception("Could not enumerate practice wallets for reconciliation")
            await asyncio.sleep(10)
