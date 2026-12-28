"""Coalesce read-only session and receipt checks on eligible retries. Trade writes always have independent transactions."""
from contextvars import Context
from dataclasses import dataclass
from uuid import UUID

from async_batcher import AsyncBatcher
from async_batcher.exceptions import QueueFullException
from cachetools import TTLCache
from sqlalchemy import ARRAY, Uuid, and_, any_, bindparam, func, select

from ..errors import APIError
from ..persistence.models import User
from . import access
from .access import Login
from .models import Entry, Trade, Wallet
from .rules import ACTIVE
from .settlement_due import needs_tick
from .supervision import CHECK_LEASE
from .tape import SYNTHETIC


# Stable statement shapes keep asyncpg's prepared statements reusable even
# when consecutive batches contain different numbers of owners and logins.
_owners = bindparam("owners", type_=ARRAY(Uuid))
_logins = bindparam("logins", type_=ARRAY(Uuid))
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
_keys = func.unnest(_owners, _logins, bindparam("commands", type_=ARRAY(Uuid))).table_valued(
    "owner", "sid", "command").render_derived()
_RECEIPTS = (
    select(_keys.c.owner, _keys.c.sid, _keys.c.command, Entry, Login.expires_at).select_from(_keys)
    .outerjoin(Entry, and_(Entry.user_id == _keys.c.owner, Entry.request_id == _keys.c.command))
    .join(Login, and_(Login.user_id == _keys.c.owner, Login.id == _keys.c.sid))
    .join(User, User.id == Login.user_id)
    .where(*access.live(_instance), User.is_active)
)


# The primary retains interactive-session semantics. Never wait for an
# account-management writer while holding a different owner's shared lock.
_OWNERS = (select(User.id).where(User.id == any_(_owners), User.is_active)
           .order_by(User.id).with_for_update(read=True, skip_locked=True))
_RECENT_RECEIPTS = _RECEIPTS.where(Login.last_seen > bindparam("active_after", callable_=lambda: access.now() - 60))


@dataclass(frozen=True)
class Checked:
    entry: Entry | None
    expires: int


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
        self.batches = self.recovered = self.yielded = 0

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
        async with state.workspace_limits.trading(), state.db.session_factory.begin() as db:
            owners = list({k[0] for k in keys})
            held = set(await db.scalars(_OWNERS, dict(owners=owners)))
            eligible = {k for k in keys if k[0] in held}
            # A fresh statement after locking sees committed revocations and
            # receipts. Old grants fall back to the normal touch and recheck.
            found = await _lookup(db, eligible, state.exchange_instance, _RECENT_RECEIPTS) if eligible else {}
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
            # Early completions immediately generate retries and downstream
            # lookups. Give waiting placements their turn before taking a
            # connection or snapshot. Subsequent batches can drain directly.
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
        params = dict(owners=list({uid for uid, _, _ in keys}), logins=list({sid for _, sid, _ in keys}),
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
        rows = await db.execute(_PENDING, {"owners": list({uid for uid, _, _ in keys})})
        due = {row.user_id for row in rows if needs_tick(row, at)}
        eligible = [key for key in keys if key[0] not in due]
        if not eligible:
            return {}
        found = await _lookup(db, eligible, state.exchange_instance)
        return {key: row for key, row in found.items() if row.entry is not None}


async def _lookup(db, keys, instance, query=_RECEIPTS):
    # Each triple comes from a distinct request. A valid grant with a missing
    # receipt is different from a missing or revoked grant.
    owners, logins, commands = zip(*keys, strict=True)
    params = dict(owners=owners, logins=logins, commands=commands, instance=instance)
    return {(owner, sid, command): Checked(entry, expires)
            for owner, sid, command, entry, expires in await db.execute(query, params)}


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
            if not bus.leader or not await db.scalar(CHECK_LEASE, {"lease": bus.lease}):
                raise APIError("unavailable", "Writer lease unavailable", 503)
            found = await _lookup(db, set(keys), state.exchange_instance)
        return [found.get(key) for key in keys]
