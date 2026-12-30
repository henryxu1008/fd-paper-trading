"""Coalesce read-only session and receipt checks on eligible retries. Trade writes always have independent transactions."""
from contextvars import Context
from dataclasses import dataclass
from uuid import UUID

from async_batcher import AsyncBatcher
from async_batcher.exceptions import QueueFullException
from cachetools import TTLCache
from sqlalchemy import ARRAY, String, Uuid, and_, any_, bindparam, func, null, select, true

from ..errors import APIError
from ..persistence.models import User
from . import access
from .command_receipts import Snapshot
from .access import Login
from .models import Entry, Trade, Wallet
from .rules import ACTIVE
from .settlement_due import needs_tick
from .supervision import CHECK_LEASE
from .tape import SYNTHETIC


def _uuid_list(name):
    # Native array binds make asyncpg discover application types on the
    # first receipt lookup on each pooled connection. Use one text bind
    # per vector and restore the native uuid[] on PostgreSQL. Inputs are
    # validated UUIDs, never arbitrary text or interpolated SQL.
    return func.string_to_array(bindparam(name, type_=String), ",").cast(ARRAY(Uuid))


def _pack(values):
    return ",".join(map(str, values))


_owners = _uuid_list("owners")
_logins = _uuid_list("logins")
_instance = bindparam("instance")
_locked = (select(Wallet.user_id).where(Wallet.user_id == any_(_owners))
           .order_by(Wallet.user_id).with_for_update(read=True, skip_locked=True).cte())
_GRANTS = (
    select(Login.user_id, Login.id, Login.last_seen, Login.expires_at, _locked.c.user_id.label("held"))
    .join(User, User.id == Login.user_id).outerjoin(_locked, _locked.c.user_id == Login.user_id)
    .where(Login.id == any_(_logins), *access.live(_instance), User.is_active)
)
_PENDING = select(Trade.user_id, Trade.status, Trade.product, Trade.checked_at, Trade.symbol,
                  Trade.side, Trade.limit_price, Trade.plan).where(
    Trade.user_id == any_(_owners), Trade.status.in_(ACTIVE))
_keys = func.unnest(_owners, _logins, _uuid_list("commands")).table_valued(
    "owner", "sid", "command").render_derived()
_RECEIPTS = (
    select(_keys.c.owner, _keys.c.sid, _keys.c.command, Login.expires_at, Entry.trade_id,
           Entry.request_id, Entry.sequence, Entry.kind, Entry.detail).select_from(_keys)
    .outerjoin(Entry, and_(Entry.user_id == _keys.c.owner, Entry.request_id == _keys.c.command))
    .join(Login, and_(Login.user_id == _keys.c.owner, Login.id == _keys.c.sid))
    .join(User, User.id == Login.user_id)
    .where(*access.live(_instance), User.is_active)
)


# The primary retains interactive-session semantics. Never wait for an
# account-management writer while holding a different owner's shared lock.
_OWNERS = (select(User.id).where(User.id == any_(_owners), User.is_active)
           .order_by(User.id).with_for_update(read=True, skip_locked=True))
_RECENT_RECEIPTS = _RECEIPTS.where(
    Login.last_seen > bindparam("active_after", callable_=lambda: access.now() - 60))

# Start with exactly one lease verdict. An empty set of authorized rows
# must still distinguish a retired reader (503) from a revoked login (401).
_lease = select(CHECK_LEASE.scalar_subquery().label("valid")).cte("reader_lease")
_authorized = _RECEIPTS.subquery()
_REPLICA = (
    select(_lease.c.valid, _authorized)
    .select_from(_lease.outerjoin(_authorized, true()))
)


# Return both sets after the lock probe. UNION ALL avoids multiplying
# active orders by intents and preserves native Decimal, UUID and JSONB types.
_intents = _RECEIPTS.add_columns(Entry.intent)
_CONFIRM = _intents.add_columns(*(null().label(c.key) for c in _PENDING.selected_columns)).union_all(
    _PENDING.with_only_columns(*(null() for _ in _intents.selected_columns), *_PENDING.selected_columns)
)


@dataclass(frozen=True, slots=True)
class Checked:
    entry: Snapshot | None
    expires: int


def _checked(row, *, replay=False):
    entry = None
    if row.sequence is not None:
        entry = Snapshot(row.trade_id, row.request_id, row.sequence, row.kind, row.detail,
                         row.intent if replay else None)
    return Checked(entry, row.expires_at)


class OrderReads:
    """Hints contain IDs only. Every decision uses current PostgreSQL rows."""

    def __init__(self, state):
        self.state = state
        # Check only the request ID before parsing a retry hint. A collision
        # can cause an extra signature check, never a shared authorization.
        self.commands = TTLCache(maxsize=8192, ttl=120)
        self.recent = TTLCache(maxsize=8192, ttl=120)
        self.lookups = AsyncBatcher.from_callable(
            self._status, max_queue_time=.002, max_batch_size=64, max_queue_size=512,
            concurrency=1, discard_cancelled=True, log_exceptions=False, processor_context=Context(),
        )
        self.reads = AsyncBatcher.from_callable(
            self._read, max_queue_time=.002, max_batch_size=64, max_queue_size=512,
            concurrency=1, discard_cancelled=True, log_exceptions=False, processor_context=Context(),
        )
        self.batches = self.recovered = self.yielded = self.parallel = 0

    async def close(self):
        await self.reads.stop()
        await self.lookups.stop()
        self.recent.clear()
        self.commands.clear()

    def remember(self, owner, command):
        self.recent[owner, command] = True
        self.commands[command] = True

    async def lookup(self, owner, sid, command):
        try:
            return await self.lookups.process((owner, sid, command))
        except QueueFullException:
            return None

    async def _status(self, keys):
        state = self.state
        # A completed batch can release dozens of cancels and portfolio
        # requests at once. Preserve FIFO even with idle pool connections.
        async with state.workspace_limits.trading(), state.db.session_factory.begin() as db:
            owners = _pack({k[0] for k in keys})
            held = set(await db.scalars(_OWNERS, dict(owners=owners)))
            eligible = {k for k in keys if k[0] in held}
            # A fresh statement after locking sees committed revocations and
            # receipts. Old grants fall back to the normal touch and recheck.
            found = {}
            if eligible:
                rows = await db.execute(_RECENT_RECEIPTS, _params(eligible, state.exchange_instance))
                found = {(r.owner, r.sid, r.command): _checked(r) for r in rows}
        return [found.get(key) for key in keys]

    async def check(self, owner: UUID, sid: UUID, command: UUID):
        if self.state.exchange_tape is not SYNTHETIC or (owner, command) not in self.recent:
            return None
        with self.state.telemetry.operation("order.retry"):
            try:
                return await self.reads.process((owner, sid, command))
            except QueueFullException:
                return None  # use the ordinary bounded admission path

    async def _read(self, keys):
        limits = self.state.workspace_limits
        if limits.queued_placements:
            # With independent receipt readers the next GET does not queue
            # on this writer. Let the one serial batch processor use spare
            # pool capacity. It only tries shared locks with SKIP LOCKED.
            bus = getattr(self.state, "replication", None)
            if (bus is not None and bus.writer and bus.leader
                    and self.state.settings.db_pool_size > limits.placements.total_tokens):
                self.parallel += 1
                return await self._probe(keys)
            # A single-process venue or small pool keeps FIFO precedence
            # for queued placements to avoid piling their followups on top.
            self.yielded += 1
            async with limits.trading():
                return await self._probe(keys)
        return await self._probe(keys)

    async def _probe(self, keys):
        state = self.state
        self.batches += 1
        # Only the recent owner of a signed request can reach this query.
        # Never wait on a competing writer while holding another user's lock.
        # A missed lock must fall back to the regular, single-wallet path.
        params = dict(owners=_pack({uid for uid, _, _ in keys}), logins=_pack({sid for _, sid, _ in keys}),
                      instance=state.exchange_instance)
        async with state.db.session_factory.begin() as db:
            rows = {(row.user_id, row.id): row for row in await db.execute(_GRANTS, params)}
            at = access.now()
            candidates, denied = set(), set()
            for key in keys:
                row = rows.get(key[:2])
                if row is None or row.expires_at <= at:
                    denied.add(key)
                elif row.held is not None and row.last_seen > at - 60:
                    candidates.add(key)
            found = await self._confirmed(db, candidates) if candidates else {}
        # The read transaction has ended. No receipt or grant is cached.
        return [Checked(None, 0) if k in denied else found.get(k) for k in keys]

    async def _confirmed(self, db, keys):
        # A separate READ COMMITTED statement after the wallet locks is
        # essential. A booking might have committed during the lock probe.
        state = self.state
        at = state.exchange_clock()
        at -= at % SYNTHETIC.tick
        rows = await db.execute(_CONFIRM, _params(keys, state.exchange_instance))
        due, found = set(), {}
        for row in rows:
            if row.user_id is not None:
                if row.user_id not in due and needs_tick(row, at):
                    due.add(row.user_id)
            elif row.sequence is not None:
                found[row.owner, row.sid, row.command] = _checked(row, replay=True)
        return {key: result for key, result in found.items() if key[0] not in due}


def _params(keys, instance):
    owners, logins, commands = zip(*keys, strict=True)
    return dict(owners=_pack(owners), logins=_pack(logins), commands=_pack(commands), instance=instance)


class ReplicaReceipts:
    """One read-only snapshot per group of lookups. No hints or wallet locks."""

    def __init__(self, state):
        self.state = state
        self.reads = AsyncBatcher.from_callable(
            self._read, max_queue_time=.003, max_batch_size=64, max_queue_size=512,
            concurrency=2, discard_cancelled=True, log_exceptions=False, processor_context=Context(),
        )

    async def close(self):
        await self.reads.stop()

    async def lookup(self, owner, sid, command):
        try:
            return await self.reads.process((owner, sid, command))
        except QueueFullException:
            raise APIError("busy", "Read capacity temporarily exhausted", 503) from None

    async def _read(self, keys):
        state = self.state
        async with state.db.session_factory.begin() as db:
            bus = state.replication
            if not bus.leader:
                raise APIError("unavailable", "Writer lease unavailable", 503)
            rows = (await db.execute(_REPLICA, dict(_params(set(keys), state.exchange_instance), lease=bus.lease))).all()
            if not rows or not rows[0].valid:
                raise APIError("unavailable", "Writer lease unavailable", 503)
            found = {(row.owner, row.sid, row.command): _checked(row)
                     for row in rows if row.owner is not None}
        return [found.get(key) for key in keys]
