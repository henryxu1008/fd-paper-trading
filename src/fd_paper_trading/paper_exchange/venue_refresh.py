"""Credential-free subscription identities and read-only reconciliation of account notifications."""
import os
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from ..api.errors import APIError
from ..persistence.models import User
from . import access, connections, venue_accounts
from .execution import TERMINAL
from .venue_adapter import Adapter
from .venue_client_transport import VenueError, require
from .venue_config import configured_accounts
from .venue_control import VenueOrder, scoped
from .venue_orders import manage
from .venue_socket import Observation


@dataclass(frozen=True, repr=False)
class Source:
    owner: UUID
    binding: str
    adapter: Adapter
    read_key: str

    @classmethod
    def live(cls, account):
        return cls(account.owner, account.binding, account.adapter, account.key_id())

    @classmethod
    def sandbox(cls, owner, conn):
        return cls(owner, conn.binding, conn.client.adapter, conn.client.stream_key())

    def resolve(self):
        if self.adapter.demo:
            venue = self.adapter.venue
            conn = connections._connection(self.owner, venue)
            require(os.getenv(f"FD_SANDBOX_{venue.upper()}_STREAM") == "1"
                    and conn and Source.sandbox(self.owner, conn) == self, "configuration")
            return conn.client
        for a in venue_accounts.accounts(self.owner):
            if a.private_stream and Source.live(a) == self:
                return a
        raise VenueError("configuration")

    async def authorize(self, state):
        # Only the operator's read key can be used for external subscriptions.
        require(state.exchange_runtime.leader, "disabled")
        async with state.db.session_factory() as db:
            require(await db.scalar(select(User.is_active).where(User.id == self.owner)), "disabled")
        target = self.resolve()
        if self.adapter.demo:
            client = target
        else:
            require(state.public_quotes, "disabled")
            client = target.client(write=False)
            require(await client.identity(write=False) == target.uid, "auth")
        self.resolve()
        require(state.exchange_runtime.leader, "disabled")
        return client

    async def refresh(self, state, orders, pending: tuple[Observation, ...] = ()):
        require(state.exchange_runtime.leader, "disabled")
        target = self.resolve()
        async with state.db.session_factory() as db:
            if self.adapter.demo:
                return await self._demo_orders(db, state) and await self._confirmed(db, pending)
            require(state.public_quotes, "disabled")
            # Follow the same original-ID and revision checks as manual lookup.
            settled = not orders or await self._orders(db, state, target)
            await venue_accounts.sync(db, target, expected=pending)
            snapshot = await venue_accounts.latest(db, target)
            return (settled and snapshot and snapshot.get("complete") and snapshot.get("matched")
                    and await self._confirmed(db, pending))

    async def _confirmed(self, db, pending):
        if not pending:
            return True
        ids = [p.order_id for p in pending]
        if self.adapter.demo:
            model = connections.SandboxOrder
            rows = await db.scalars(select(model).where(
                model.user_id == self.owner, model.binding == self.binding, model.venue == self.adapter.venue,
                model.venue_order_id.in_(ids),
            ))
            local = {("spot", r.symbol, r.venue_order_id): r for r in rows}
            # Demo credentials only manage orders created by this app.
            return all(r.verified(order.status, order.filled) for r in pending
                       if (order := local.get((r.product, r.symbol, r.order_id))) is not None)
        orders = await db.scalars(select(VenueOrder).where(
            VenueOrder.owner == self.owner, VenueOrder.binding == self.binding, VenueOrder.venue_order_id.in_(ids),
        ))
        local = {(o.fields["product"], o.fields["symbol"], o.venue_order_id): o for o in orders}
        for receipt in pending:
            order = local.get((receipt.product, receipt.symbol, receipt.order_id))
            if order and not receipt.verified(order.status, order.filled):
                return False
        return True

    async def _orders(self, db, state, account):
        ids = list(await db.scalars(scoped(VenueOrder, account).where(
            VenueOrder.status.not_in(TERMINAL),
        ).with_only_columns(VenueOrder.request_id)))
        await db.commit()
        settled = True
        for rid in ids:
            require(state.exchange_runtime.leader, "disabled")
            try:
                await manage(db, state, account, rid, cancel=False)
            except VenueError:
                await db.rollback()
                settled = False
        return settled

    async def _demo_orders(self, db, state):
        model = connections.SandboxOrder
        ids = list(await db.scalars(select(model.request_id).where(
            model.user_id == self.owner, model.binding == self.binding, model.venue == self.adapter.venue,
            model.status.not_in(TERMINAL),
        ).order_by(model.updated_at)))
        await db.commit()
        orders = connections.SandboxOrders(db, self.owner, self.adapter.venue)
        settled = True
        for rid in ids:
            require(state.exchange_runtime.leader, "disabled")
            self.resolve()
            user = await access.locked_user(db, self.owner)
            require(user and user.is_active, "disabled")
            try:
                row = await orders.lookup(str(rid))
                if row["status"] in ("unknown", "submitting", "cancel_pending"):
                    settled = False
            except APIError:
                await db.rollback()
                settled = False
        return settled


def demo_enabled(venue):
    return os.getenv(f"FD_SANDBOX_{venue.upper()}_STREAM") == "1"


async def sources(state):
    wanted = set()
    if state.public_quotes:
        wanted.update(Source.live(a) for a in configured_accounts() if a.private_stream)
    for venue in ("okx", "binance"):
        if not demo_enabled(venue):
            continue
        try:
            owner = UUID(os.getenv(f"FD_SANDBOX_{venue.upper()}_OWNER", ""))
        except ValueError:
            continue
        conn = connections._connection(owner, venue)
        if conn:
            wanted.add(Source.sandbox(owner, conn))
    if not wanted:
        return set()
    async with state.db.session_factory() as db:
        active = set(await db.scalars(select(User.id).where(
            User.id.in_({s.owner for s in wanted}), User.is_active.is_(True),
        )))
    return {s for s in wanted if s.owner in active}
