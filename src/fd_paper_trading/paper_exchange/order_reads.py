"""Coalesce read-only session and receipt checks on eligible retries. Trade writes always have independent transactions."""
from contextvars import Context
from dataclasses import dataclass
from uuid import UUID

from async_batcher import AsyncBatcher
from async_batcher.exceptions import QueueFullException
from cachetools import TTLCache
from sqlalchemy import ARRAY, Uuid, and_, any_, bindparam, func, select

from ..persistence.models import User
from . import access
from .access import Login
from .models import Entry, Trade, Wallet
from .rules import ACTIVE
from .settlement_due import needs_tick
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
    select(Entry, Login.id, Login.expires_at).select_from(_keys)
    .join(Entry, and_(Entry.user_id == _keys.c.owner, Entry.request_id == _keys.c.command))
    .join(Login, and_(Login.user_id == _keys.c.owner, Login.id == _keys.c.sid))
    .join(User, User.id == Login.user_id)
    .where(*access.live(_instance), User.is_active)
)


@dataclass(frozen=True)
class Checked:
    entry: Entry | None
    expires: int


class OrderReads:
    """Hints contain IDs only. Every decision uses current PostgreSQL rows."""

    def __init__(self, state):
        self.state = state
        self.recent = TTLCache(maxsize=8192, ttl=120)
        self.reads = AsyncBatcher.from_callable(
            self._read, max_queue_time=.002, max_batch_size=64, max_queue_size=512,
            concurrency=1, discard_cancelled=True, log_exceptions=False, processor_context=Context(),
        )
        self.batches = self.recovered = 0

    async def close(self):
        await self.reads.stop()
        self.recent.clear()

    async def check(self, owner: UUID, sid: UUID, command: UUID):
        if self.state.exchange_tape is not SYNTHETIC or self.recent.get(command) != owner:
            return None
        with self.state.telemetry.operation("order.retry"):
            try:
                return await self.reads.process((owner, sid, command))
            except QueueFullException:
                return None  # use the ordinary bounded admission path

    async def _read(self, keys):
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
        owners, logins, commands = zip(*eligible, strict=True)
        params = dict(owners=owners, logins=logins, commands=commands, instance=state.exchange_instance)
        return {(entry.user_id, sid, entry.request_id): Checked(entry, expires)
                for entry, sid, expires in await db.execute(_RECEIPTS, params)}
