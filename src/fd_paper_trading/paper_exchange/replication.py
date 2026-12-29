"""A lease-bound control connection for each synthetic quote process.

PostgreSQL remains authoritative. NOTIFY carries cache eviction and missing
observation hints. The next frame repairs a lost or delayed hint.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from itertools import chain, islice
from time import monotonic
from uuid import UUID

import asyncpg
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session
from starlette.exceptions import WebSocketException

from ..errors import APIError
from ..persistence.models import User
from . import access
from .deployment import trial_enabled, verify_workspace
from .migrate import HEAD, HEALTHY_SCHEMA
from .models import Entry, EquityPoint, Message, Wallet
from .portfolio import observed_portfolio
from .service import Exchange
from .supervision import CHECK_LEASE, CURRENT_LEASE

log = logging.getLogger(__name__)

# Only the backend still holding the associated reader slot can request a
# sample. No credential, value, timestamp or trade is accepted from a reader.
_HAS_SLOT = text("""
    EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' AND granted
        AND mode='ExclusiveLock' AND objsubid=1 AND pid=:pid
        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND classid=:high AND objid=:low)
""")


def _slot(owner, index):
    # One negative bigint namespace, separate from the positive control locks.
    # A collision conservatively shares capacity, never grants an extra slot.
    return -1 - (((owner.int & ((1 << 60) - 1)) << 3) + index)


@asynccontextmanager
async def shared_stream(state, owner):
    """Enforce the process-local stream budget across all sibling processes."""
    bus = getattr(state, "replication", None)
    if bus is None:
        yield
        return
    try:
        connection, key = await bus.reserve(owner, state.workspace_limits.streams.per_owner)
        try:
            yield
        except asyncio.CancelledError:
            if connection is not bus.connection:
                raise WebSocketException(1013) from None
            raise
        finally:
            await bus.release(connection, key, owner)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        raise WebSocketException(1013) from None


class Replication:
    # This object stands in for the scheduler on a read replica. A replica
    # can serve only while the actual elected process holds its original lease.
    scheduler = True

    def __init__(self, state, lease, *, writer=False):
        self.state = state
        self.lease = lease
        self.writer = writer
        self.channel = "fd_account_" + lease.hex
        self.samples = "fd_observe_" + lease.hex
        self._missing = set()
        self._pending = {}
        self._sample_ready = asyncio.Event()
        self._observer = None
        self.connection = None
        self.checked = 0
        self._lock = asyncio.Lock()
        self._held = {}
        self._changed = set()
        self._wake = asyncio.Event()
        self._task = None
        self.received = self.reconnects = self.sent = 0

    @property
    def leader(self):
        conn = self.connection
        return conn is not None and not conn.is_closed() and monotonic() - self.checked < 3

    def _lost(self, conn):
        if conn is not self.connection:
            return
        self.connection = None
        self.checked = 0
        self.state.exchange_feed.invalidate()
        for task in self._held.values():
            task.cancel()
        self._held.clear()
        self._missing.clear()
        self._pending.clear()
        self._wake.set()

    def _disconnect(self, conn):
        self._lost(conn)
        if not conn.is_closed():
            conn.terminate()

    async def reserve(self, owner, limit):
        # Session-level advisory locks are reentrant. Never try the same
        # locally held slot twice, including during concurrent handshakes.
        async with self._lock:
            if not self.leader:
                raise WebSocketException(1013)
            conn = self.connection
            for index in range(limit):
                key = _slot(owner, index)
                if key in self._held:
                    continue
                try:
                    won = await conn.fetchval(
                        f"SELECT CASE WHEN ({CURRENT_LEASE}) THEN pg_try_advisory_lock($2) END",
                        self.lease, key,
                    )
                except BaseException:
                    # A cancelled statement might already have acquired its lock.
                    self._disconnect(conn)
                    raise
                if self.connection is not conn or won is None:
                    raise WebSocketException(1013)
                if won:
                    self._held[key] = asyncio.current_task()
                    return conn, key
            raise APIError("rate_limited", "Account concurrency limit reached", 429)

    async def release(self, conn, key, owner):
        async with self._lock:
            if conn is self.connection:
                self._held.pop(key, None)
                self._missing.discard(owner)
                if not self.writer:
                    self._pending.pop(owner, None)
                try:
                    await conn.fetchval("SELECT pg_advisory_unlock($1)", key)
                except BaseException:
                    self._disconnect(conn)
                    raise

    def unobserved(self, uid):
        if not self.writer and any(_slot(uid, i) in self._held
                                   for i in range(self.state.workspace_limits.streams.per_owner)):
            self._missing.add(uid)

    def delivered(self, uid):
        # Only after the original grant was rechecked and a frame sent.
        if uid not in self._missing:
            return
        self._missing.discard(uid)
        for i in range(self.state.workspace_limits.streams.per_owner):
            if self._held.get(_slot(uid, i)) is asyncio.current_task():
                self._pending[uid] = i
                self._wake.set()
                return

    def _requested(self, conn, pid, _channel, data):
        if conn is not self.connection or not self.writer:
            return
        for item in data.split(","):
            if (len(item) != 33 or item[-1] not in "0123456789"
                    or int(item[-1]) >= self.state.workspace_limits.streams.per_owner):
                continue
            try:
                owner = UUID(hex=item[:-1])
            except ValueError:
                continue
            if len(self._pending) < 6144:  # six readers, 1024 grants each
                self._pending.setdefault(owner, (pid, _slot(owner, int(item[-1]))))
        if self._pending:
            self._sample_ready.set()

    async def _observe(self):
        # Separate from the lease heartbeat. Process one wallet at a time,
        # with no backlog once a slot disappears. A missing point is hinted
        # again on the next valid frame, including after lost notifications.
        while True:
            await self._sample_ready.wait()
            self._sample_ready.clear()
            while self._pending and self.leader:
                owner = next(iter(self._pending))
                pid, key = self._pending.pop(owner)
                try:
                    await self._record(owner, pid, key)
                except Exception:
                    # Avoid logging a wallet identifier or SQL arguments.
                    log.warning("Hourly replica observation deferred until the next frame")

    async def _record(self, owner, pid, key):
        # Lock only existing wallets. Busy wallets retry on the next frame.
        async with self.state.db.session_factory() as db:
            now = self.state.exchange_clock()
            login = select(access.Login.id).join(User, User.id == access.Login.user_id).where(
                access.Login.user_id == owner, *access.live(self.state.exchange_instance), User.is_active)
            observed = select(EquityPoint.hour).where(EquityPoint.user_id == owner,
                                                      EquityPoint.hour == now // 3600)
            check = select(Wallet.user_id).where(
                Wallet.user_id == owner, login.exists(), ~observed.exists(),
                CHECK_LEASE.bindparams(lease=self.lease).scalar_subquery(),
                _HAS_SLOT.bindparams(pid=pid, high=(key >> 32) & 0xffffffff, low=key & 0xffffffff),
            ).with_for_update(read=True, skip_locked=True)
            if await db.scalar(check) is not None:
                exchange = Exchange(db, owner, lambda: now, self.state.exchange_tape)
                await observed_portfolio(exchange, positions_only=True)

    def _notify(self, conn, _pid, _channel, data):
        if conn is not self.connection:
            return
        self.received += 1
        feed = self.state.exchange_feed
        if data == "*":
            feed.invalidate()
            return
        for item in data.split(","):
            try:
                owner = UUID(hex=item)
            except ValueError:
                continue
            feed.invalidate(owner)

    async def _connect(self):
        url = self.state.db.engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        conn = await asyncpg.connect(url, timeout=3, command_timeout=2,
                                     server_settings={"default_transaction_read_only": "on"})
        try:
            workspace = await conn.fetchval(f"""
                SELECT workspace_id FROM exchange_venue, exchange_schema_version
                WHERE id=1 AND source='local_synthetic' AND version_num=$1 AND trial_mode=$2
                  AND {HEALTHY_SCHEMA}
            """, HEAD, trial_enabled())
            verify_workspace(workspace)
            if not await conn.fetchval(CURRENT_LEASE, self.lease):
                raise RuntimeError("Inactive practice lease")
            if self.writer:
                await conn.add_listener(self.samples, self._requested)
            else:
                await conn.add_listener(self.channel, self._notify)
            conn.add_termination_listener(self._lost)
            self.state.exchange_feed.invalidate()
        except BaseException:
            conn.terminate()
            raise
        self.checked = monotonic()
        self.connection = conn

    async def _run(self):
        backoff = .1
        while True:
            conn = self.connection
            try:
                if conn is None:
                    await self._connect()
                    self.reconnects += 1
                    backoff = .1
                    continue
                try:
                    await asyncio.wait_for(self._wake.wait(), .5)
                except TimeoutError:
                    pass
                self._wake.clear()
                async with self._lock:
                    if self.connection is not conn:
                        continue
                    if not await conn.fetchval(CURRENT_LEASE, self.lease):
                        self._disconnect(conn)
                        continue
                    self.checked = monotonic()
                    if not self.writer and self._pending:
                        owners = list(islice(self._pending, 128))
                        payload = ",".join(uid.hex + str(self._pending.pop(uid)) for uid in owners)
                        await conn.execute("SELECT pg_notify($1, $2)", self.samples, payload)
                        if self._pending:
                            self._wake.set()
                    if self._changed:
                        payload = "*" if len(self._changed) > 128 else ",".join(u.hex for u in self._changed)
                        self._changed.clear()
                        await conn.execute("SELECT pg_notify($1, $2)", self.channel, payload)
                        self.sent += 1
            except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError, RuntimeError):
                if conn is not None:
                    self._disconnect(conn)
                await asyncio.sleep(backoff)
                backoff = min(3, backoff * 2)

    def _transaction_owners(self, session):
        tx = session.get_nested_transaction() or session.get_transaction()
        return session.info.setdefault(self, {}).setdefault(tx, set())

    def stage_spot_owner(self, session: Session, owner: UUID) -> None:
        """A Core posting bypasses after_flush. Reuse the same commit and rollback hooks."""
        if not self.writer or session.bind is not self.state.db.engine.sync_engine or not session.in_transaction():
            raise RuntimeError("Spot posting outside the writer transaction")
        self._transaction_owners(session).add(owner)

    def _flush(self, session, _context):
        if session.bind is not self.state.db.engine.sync_engine:
            return
        owners = self._transaction_owners(session)
        for row in chain(session.new, session.dirty, session.deleted):
            if isinstance(row, (Entry, Message, Wallet)):
                owners.add(row.user_id)
                if len(owners) > 128:
                    break

    def _committed(self, session):
        # Savepoints only merge into their parent on RELEASE. Rolled-back
        # changes are discarded even when the outer transaction commits.
        groups = session.info.get(self, {})
        tx = session.get_nested_transaction() or session.get_transaction()
        owners = groups.pop(tx, ())
        if not owners:
            return
        if tx.nested:
            groups.setdefault(tx.parent, set()).update(owners)
            return
        if len(self._changed) <= 128:
            self._changed.update(owners)
        self._wake.set()

    def _finished(self, session, transaction):
        if transaction.nested:
            session.info.get(self, {}).pop(transaction, None)
        if transaction.parent is None:
            session.info.pop(self, None)

    async def start(self):
        await self._connect()
        if self.writer:
            self._observer = asyncio.create_task(self._observe())
            event.listen(Session, "after_flush", self._flush)
            event.listen(Session, "after_commit", self._committed)
            event.listen(Session, "after_transaction_end", self._finished)
        self._task = asyncio.create_task(self._run())

    async def close(self):
        if not self._task:
            return
        if self.writer:
            self._observer.cancel()
            await asyncio.gather(self._observer, return_exceptions=True)
            event.remove(Session, "after_flush", self._flush)
            event.remove(Session, "after_commit", self._committed)
            event.remove(Session, "after_transaction_end", self._finished)
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        self._task = None
        if self.connection is not None:
            self._disconnect(self.connection)
