"""Owner-bound, durable orders on third-party spot simulation accounts only."""

import hashlib
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from . import access, demo_config, order_history, vault_runtime as vault
from .demo_records import DemoRun, SandboxOrder, latest, public_orders
from .order_receipts import TERMINAL, merge_receipt
from .sandbox import Sandbox, SandboxError, sandbox_adapter
from .vault_store import VaultError
from .venue_adapter import Adapter, Site, Venue
from .venue_subscription import sandbox_status

Operation = Literal["place", "fetch", "cancel"]


@dataclass(frozen=True, repr=False)
class Connection:
    client: Sandbox
    binding: str
    enabled: bool
    private_stream: bool = False


def demo_adapter(uid, venue):
    if not vault.enabled():
        return sandbox_adapter(venue)
    try:
        item = vault.demo(uid, venue)
        return item.profile.adapter if item else Adapter(venue, Site.GLOBAL, True)
    except VaultError:
        raise SandboxError("site") from None


def _connection(uid: UUID, venue: Venue) -> Connection | None:
    account = demo_config.resolve(uid, venue)
    if not account:
        return None
    try:
        client = Sandbox(venue, *account.values, adapter=account.adapter, generation=account.generation)
    except SandboxError:
        return None
    return Connection(client, account.binding, account.enabled, account.private_stream)


def _require(uid: UUID, venue: Venue) -> Connection:
    conn = _connection(uid, venue)
    if not conn:
        raise APIError("sandbox_not_configured", "No simulation account configured for this user", 403)
    return conn


def review_id(state, uid: UUID, conn: Connection) -> str:
    adapter = conn.client.adapter
    fields = (str(state.exchange_instance), str(uid), conn.binding, adapter.venue, adapter.site,
              str(conn.enabled), conn.client.stream_key(), *adapter.symbols)
    return hashlib.sha256("\0".join(fields).encode()).hexdigest()


def check_review(state, uid: UUID, venue: Venue, review: str):
    conn = _require(uid, venue)
    if review_id(state, uid, conn) != review:
        raise APIError("sandbox_conflict", "Simulation account changed. Refresh the order form", 409)
    return conn.client.stream_key()


def _failure(code: str | None) -> APIError:
    if code == "not_found":
        return APIError("sandbox_not_found", "Simulation order not found", 404)
    if code == "restricted":
        return APIError("sandbox_restricted", "The venue restricts access from this environment", 403)
    if code == "auth":
        return APIError("sandbox_auth", "Simulation account authentication failed", 502)
    return APIError("sandbox_unavailable", "Cannot confirm the simulation order. Check again.", 503)


async def overview(db: AsyncSession, uid: UUID, state=None) -> dict:
    connections = []
    for venue in ("binance", "okx"):
        conn = _connection(uid, venue)
        managed = vault.enabled()
        status = dict(source="system" if managed else "environment", status="ready" if conn else "missing",
                      trading_key=True, expires_at=None, events=[])
        try:
            adapter = demo_adapter(uid, venue).describe()
            if managed and (item := vault.demo(uid, venue)):
                status = item.public()
        except (SandboxError, VaultError):
            adapter = None
            status["status"] = "unavailable"
        connections.append({"venue": venue, "configured": bool(conn), "enabled": bool(conn and conn.enabled),
                            "review_id": review_id(state, uid, conn) if conn and state else None,
                            "adapter": adapter, "credential": status, "stream": sandbox_status(state, uid, conn)})
    site = next((c["adapter"]["site"] for c in connections if c["venue"] == "okx" and c["adapter"]), None)
    return {"owner_id": uid, "connections": connections, "okx_site": site,
            "public_quotes": bool(state and state.public_quotes),
            "orders": await public_orders(db, uid),
            "okx_rehearsal": await latest(db, uid)}


async def check(db: AsyncSession, uid: UUID, venue: Venue) -> dict:
    conn = _require(uid, venue)
    await db.commit()  # Release the interactive user lock before any network I/O.
    try:
        await conn.client.check(conn.client.adapter.symbols[0])
        instruments = await conn.client.instruments()
    except SandboxError as exc:
        raise _failure(exc.code) from None
    if _require(uid, venue).client.stream_key() != conn.client.stream_key():
        raise APIError("sandbox_conflict", "Simulation credentials changed", 409)
    return {"ok": True, "instruments": instruments, "adapter": conn.client.adapter.describe()}


@dataclass
class SandboxOrders:
    """Called after interactive authentication has locked the owner row."""

    db: AsyncSession
    uid: UUID
    venue: Venue
    reviewed_key: str | None = None

    async def place(self, request_id: UUID, fields: dict) -> dict:
        if await self.db.get(DemoRun, (self.uid, request_id)):
            raise APIError("sandbox_conflict", "Reserved for an OKX Demo rehearsal", 409)
        return await self._place(request_id, fields)

    async def rehearse(self, run: DemoRun) -> dict:
        if (self.venue != "okx" or run.user_id != self.uid or run.started_at is not None
                or _require(self.uid, self.venue).binding != run.binding):
            raise APIError("sandbox_conflict", "Simulation review changed", 409)
        fields = {k: run.proposal[k] for k in ("symbol", "side", "price", "quantity")}
        return await self._place(run.request_id, fields, run)

    async def _place(self, request_id: UUID, fields: dict, run: DemoRun | None = None) -> dict:
        previous = await self.db.get(SandboxOrder, (self.uid, request_id))
        if previous:
            if run or previous.venue != self.venue or any(getattr(previous, k) != v for k, v in fields.items()):
                raise APIError("sandbox_conflict", "Request ID already used for a different order", 409)
            return previous.public()

        conn = _require(self.uid, self.venue)
        expected = run.proposal.get("account_version") if run else self.reviewed_key
        if (run or expected) and expected != conn.client.stream_key():
            raise APIError("sandbox_conflict", "Simulation credentials changed", 409)
        if not conn.client.adapter.supports("spot", fields["symbol"]):
            raise APIError("sandbox_conflict", "Market is not configured", 409)
        if not conn.enabled:
            raise APIError("sandbox_disabled", "New simulation orders are disabled", 403)
        now = access.now()
        if run:
            run.started_at, run.retry_at = now, now + 45
        row = SandboxOrder(
            user_id=self.uid, venue=self.venue, request_id=request_id, client_id=uuid4().hex,
            binding=conn.binding, created_at=now, updated_at=now, status="submitting", revision=0, **fields,
        )
        self.db.add(row)
        return await self._send(conn.client, row, "place", run)

    async def lookup(self, order_id: str) -> dict:
        return await self._manage(UUID(order_id), "fetch")

    async def cancel(self, order_id: UUID, *, request_id: UUID | None = None) -> dict:
        return await self._manage(order_id, "cancel")

    async def _manage(self, order_id: UUID, operation: Operation) -> dict:
        row = await self.db.get(SandboxOrder, (self.uid, order_id), with_for_update=True, populate_existing=True)
        if not row or row.venue != self.venue:
            raise _failure("not_found")
        if row.status in TERMINAL:
            if operation == "cancel":
                raise APIError("sandbox_terminal", "Order is already final", 409)
            return row.public()
        conn = _require(self.uid, self.venue)
        if row.binding != conn.binding:
            raise APIError("sandbox_conflict", "The original simulation credentials are required", 409)
        if (row.busy_until or 0) > access.now() or (operation == "cancel" and row.status not in ("open", "partial")):
            raise APIError("sandbox_busy", "Check the outstanding request first", 409)
        if operation == "cancel":
            if not row.venue_order_id:
                raise APIError("sandbox_busy", "Check the original order before canceling", 409)
            row.status = "cancel_pending"
        run = await self.db.get(DemoRun, (self.uid, order_id), populate_existing=True)
        return await self._send(conn.client, row, operation, run)

    async def _send(self, client: Sandbox, row: SandboxOrder, operation: Operation,
                    run: DemoRun | None = None) -> dict:
        # Commit intent before transmission. A crash between commit and response
        # can only be recovered via lookup; replays never call place a second time.
        row.revision += 1
        revision = row.revision
        row.busy_until = access.now() + 30
        if operation != "fetch":
            row.updated_at = access.now()
            order_history.record(self.db, row, client.adapter, operation + "_intent")
        before = order_history.state_of(row)
        await self.db.commit()
        failure = None
        reply = None
        try:
            if operation == "place" and not run:
                await client.validate_order(row.symbol, row.quantity, row.price)
            # Recheck the complete generation after the durable reservation and public lookup.
            current = _connection(self.uid, self.venue)
            if (not current or current.binding != row.binding or current.client.stream_key() != client.stream_key()
                    or current.client.adapter != client.adapter or operation == "place" and not current.enabled):
                raise SandboxError("rejected")
            if operation == "place":
                args = (row.client_id, row.symbol, row.side, row.quantity, row.price)
                reply = await client.place(*args, post_only=True) if run else await client.place(*args)
            elif operation == "cancel":
                reply = await client.cancel(row.client_id, row.symbol, row.venue_order_id)
            else:
                expected = dict(side=row.side, price=row.price, quantity=row.quantity, created_at=row.created_at,
                                product="spot", margin_mode="cash")
                reply = await client.fetch(row.client_id, row.symbol, row.venue_order_id,
                                           expected=expected, post_only=run is not None)
        except SandboxError as exc:
            failure = exc.code

        await self.db.refresh(row, with_for_update=True)
        if row.revision != revision:
            return row.public()
        row.busy_until = None
        error = None
        if reply:
            try:
                merge_receipt(row, reply, row.quantity)
            except (ArithmeticError, ValueError):
                error = _failure("unavailable")
            row.updated_at = access.now()
        elif operation == "place":
            row.status = "rejected" if failure in ("rejected", "auth", "restricted") else "unknown"
            row.updated_at = access.now()
        elif operation == "fetch" or failure != "unavailable":
            error = _failure(failure)
        if run and not error and (reply or row.status == "rejected"):
            await self.db.refresh(run, with_for_update=True)
            run.observe(operation, row)
        await order_history.reconcile(
            self.db, row, client.adapter, operation, before,
            failed=bool(error or not reply and row.status != "rejected"),
        )
        # An ambiguous cancel remains pending. Neither a timeout nor a missing
        # venue order is evidence of a successful cancellation.
        await self.db.commit()
        if error:
            raise error
        return row.public()
