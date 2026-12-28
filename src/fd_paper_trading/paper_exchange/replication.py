"""A lease-bound control connection for each synthetic quote process.

PostgreSQL remains the only authoritative source. NOTIFY carries cache eviction
hints only. The regular one-second reads also repair a lost or delayed hint.
"""
import asyncio
from contextlib import asynccontextmanager
from itertools import chain
from time import monotonic
from uuid import UUID

import asyncpg
from sqlalchemy import event
from sqlalchemy.orm import Session
from starlette.exceptions import WebSocketException

from ..errors import APIError
from .deployment import verify_workspace
from .migrate import HEAD, HEALTHY_SCHEMA
from .models import Entry, Message, Wallet
from .supervision import CURRENT_LEASE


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
            await bus.release(connection, key)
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

    async def release(self, conn, key):
        async with self._lock:
            if conn is self.connection:
                self._held.pop(key, None)
                try:
                    await conn.fetchval("SELECT pg_advisory_unlock($1)", key)
                except BaseException:
                    self._disconnect(conn)
                    raise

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
                WHERE id=1 AND source='local_synthetic' AND version_num=$1 AND {HEALTHY_SCHEMA}
            """, HEAD)
            verify_workspace(workspace)
            if not await conn.fetchval(CURRENT_LEASE, self.lease):
                raise RuntimeError("Inactive practice lease")
            if not self.writer:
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

    def _flush(self, session, _context):
        if session.bind is not self.state.db.engine.sync_engine:
            return
        tx = session.get_nested_transaction() or session.get_transaction()
        owners = session.info.setdefault(self, {}).setdefault(tx, set())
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
            event.listen(Session, "after_flush", self._flush)
            event.listen(Session, "after_commit", self._committed)
            event.listen(Session, "after_transaction_end", self._finished)
        self._task = asyncio.create_task(self._run())

    async def close(self):
        if not self._task:
            return
        if self.writer:
            event.remove(Session, "after_flush", self._flush)
            event.remove(Session, "after_commit", self._committed)
            event.remove(Session, "after_transaction_end", self._finished)
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        self._task = None
        if self.connection is not None:
            self._disconnect(self.connection)
