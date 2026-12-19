"""Owner-bound, durable orders on third-party spot simulation accounts only."""

import hashlib
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..api.errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access
from .execution import Venue
from .sandbox import Sandbox, SandboxError, Snapshot

TERMINAL = ("filled", "canceled", "rejected")
Operation = Literal["place", "fetch", "cancel"]


class SandboxOrder(ExchangeBase):
    __tablename__ = "exchange_sandbox_orders"
    __table_args__ = (
        CheckConstraint("venue IN ('binance','okx')"),
        CheckConstraint("status IN ('submitting','unknown','open','partial','cancel_pending',"
                        "'canceled','filled','rejected')"),
        Index("ix_exchange_sandbox_owner_time", "user_id", "created_at"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    venue: Mapped[str] = mapped_column(String(8))
    binding: Mapped[str] = mapped_column(String(64))
    client_id: Mapped[str] = mapped_column(String(32), unique=True)
    venue_order_id: Mapped[str | None] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(12))
    side: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[str] = mapped_column(String(19))
    price: Mapped[str] = mapped_column(String(19))
    filled: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    # A late response may not overwrite a newer reconciliation after a restart.
    revision: Mapped[int] = mapped_column(BigInteger, default=0)
    busy_until: Mapped[int | None] = mapped_column(BigInteger)

    def public(self) -> dict:
        return {name: getattr(self, name) for name in (
            "request_id", "venue", "client_id", "venue_order_id", "symbol", "side",
            "quantity", "price", "filled", "status", "created_at", "updated_at",
        )}


@dataclass(frozen=True, repr=False)
class Connection:
    client: Sandbox
    binding: str
    enabled: bool


def _connection(uid: UUID, venue: Venue) -> Connection | None:
    prefix = f"FD_SANDBOX_{venue.upper()}_"
    if os.getenv(prefix + "OWNER") != str(uid):
        return None
    key = os.getenv(prefix + "KEY", "")
    secret = os.getenv(prefix + "SECRET", "")
    phrase = os.getenv(prefix + "PASSPHRASE", "") if venue == "okx" else ""
    if not key or not secret or (venue == "okx" and not phrase):
        return None
    try:
        client = Sandbox(venue, key, secret, phrase)
    except SandboxError:
        return None
    return Connection(client, hashlib.sha256(key.encode()).hexdigest(), os.getenv(prefix + "ENABLED") == "1")


def _require(uid: UUID, venue: Venue) -> Connection:
    conn = _connection(uid, venue)
    if not conn:
        raise APIError("sandbox_not_configured", "No simulation account configured for this user", 403)
    return conn


def _failure(code: str | None) -> APIError:
    if code == "not_found":
        return APIError("sandbox_not_found", "Simulation order not found", 404)
    if code == "restricted":
        return APIError("sandbox_restricted", "The venue restricts access from this environment", 403)
    if code == "auth":
        return APIError("sandbox_auth", "Simulation account authentication failed", 502)
    return APIError("sandbox_unavailable", "Cannot confirm the simulation order. Check again.", 503)


async def overview(db: AsyncSession, uid: UUID) -> dict:
    connections = []
    for venue in ("binance", "okx"):
        conn = _connection(uid, venue)
        connections.append({"venue": venue, "configured": bool(conn), "enabled": bool(conn and conn.enabled)})
    # Never page an outstanding order out of reach of the cancel control.
    query = select(SandboxOrder).where(SandboxOrder.user_id == uid).order_by(
        SandboxOrder.created_at.desc(), SandboxOrder.request_id.desc()
    )
    active = await db.scalars(query.where(SandboxOrder.status.not_in(TERMINAL)))
    recent = await db.scalars(query.where(SandboxOrder.status.in_(TERMINAL)).limit(30))
    return {"owner_id": uid, "connections": connections, "orders": [row.public() for row in (*active, *recent)]}


async def check(db: AsyncSession, uid: UUID, venue: Venue) -> dict:
    conn = _require(uid, venue)
    await db.commit()  # Release the interactive user lock before any network I/O.
    try:
        await conn.client.check("BTCUSDT")
    except SandboxError as exc:
        raise _failure(exc.code) from None
    return {"ok": True}


def _merge(row: SandboxOrder, reply: Snapshot) -> None:
    # Do not merge a response for a different order or roll back a partial fill.
    if row.venue_order_id and reply.venue_order_id != row.venue_order_id:
        raise _failure("unavailable")
    previous = Decimal(row.filled or "0")
    filled = Decimal(reply.filled) if reply.filled is not None else previous
    size = Decimal(row.quantity)
    if (not previous <= filled <= size
            or reply.status == "filled" and filled != size
            or reply.status == "partial" and not 0 < filled < size
            or reply.status in ("open", "rejected") and filled):
        raise _failure("unavailable")
    if reply.filled is not None:
        row.filled = reply.filled
    if reply.venue_order_id:
        row.venue_order_id = reply.venue_order_id
    row.status = reply.status


@dataclass
class SandboxOrders:
    """Called after interactive authentication has locked the owner row."""

    db: AsyncSession
    uid: UUID
    venue: Venue

    async def place(self, request_id: UUID, fields: dict) -> dict:
        previous = await self.db.get(SandboxOrder, (self.uid, request_id))
        if previous:
            if previous.venue != self.venue or any(getattr(previous, k) != v for k, v in fields.items()):
                raise APIError("sandbox_conflict", "Request ID already used for a different order", 409)
            return previous.public()

        conn = _require(self.uid, self.venue)
        if not conn.enabled:
            raise APIError("sandbox_disabled", "New simulation orders are disabled", 403)
        now = access.now()
        row = SandboxOrder(
            user_id=self.uid, venue=self.venue, request_id=request_id, client_id=uuid4().hex,
            binding=conn.binding, created_at=now, updated_at=now, status="submitting", revision=0, **fields,
        )
        self.db.add(row)
        return await self._send(conn.client, row, "place")

    async def lookup(self, order_id: str) -> dict:
        return await self._manage(UUID(order_id), "fetch")

    async def cancel(self, order_id: UUID, *, request_id: UUID | None = None) -> dict:
        return await self._manage(order_id, "cancel")

    async def _manage(self, order_id: UUID, operation: Operation) -> dict:
        row = await self.db.get(SandboxOrder, (self.uid, order_id), with_for_update=True)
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
            row.status = "cancel_pending"
        return await self._send(conn.client, row, operation)

    async def _send(self, client: Sandbox, row: SandboxOrder, operation: Operation) -> dict:
        # Commit intent before transmission. A crash between commit and response
        # can only be recovered via lookup; replays never call place a second time.
        row.revision += 1
        revision = row.revision
        row.busy_until = access.now() + 30
        if operation != "fetch":
            row.updated_at = access.now()
        await self.db.commit()
        failure = None
        reply = None
        try:
            if operation == "place":
                reply = await client.place(row.client_id, row.symbol, row.side, row.quantity, row.price)
            elif operation == "cancel":
                reply = await client.cancel(row.client_id, row.symbol)
            else:
                reply = await client.fetch(row.client_id, row.symbol)
        except SandboxError as exc:
            failure = exc.code

        await self.db.refresh(row, with_for_update=True)
        if row.revision != revision:
            return row.public()
        row.busy_until = None
        error = None
        if reply:
            try:
                _merge(row, reply)
            except APIError as exc:
                error = exc
            row.updated_at = access.now()
        elif operation == "place":
            row.status = "rejected" if failure in ("rejected", "auth", "restricted") else "unknown"
            row.updated_at = access.now()
        elif operation == "fetch" or failure != "unavailable":
            error = _failure(failure)
        # An ambiguous cancel remains pending. Neither a timeout nor a missing
        # venue order is evidence of a successful cancellation.
        await self.db.commit()
        if error:
            raise error
        return row.public()
