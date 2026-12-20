"""Select an execution boundary from the authenticated route, never from an order body."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol
from uuid import UUID

from ..api.errors import APIError
from .review import orders
from .service import Exchange

Venue = Literal["binance", "okx"]


class OrderExecution(Protocol):
    """Order identifiers belong to the selected environment and account."""

    async def place(self, request_id: UUID, fields: dict) -> dict: ...
    async def lookup(self, order_id: str) -> dict: ...
    async def cancel(self, order_id: UUID, *, request_id: UUID | None = None) -> dict: ...


@dataclass
class LocalOrders:
    exchange: Exchange

    async def place(self, request_id: UUID, fields: dict) -> dict:
        return await self.exchange.execute(request_id, {**fields, "action": "place"})

    async def lookup(self, order_id: str) -> dict:
        # Match the order center's grouping of partial fills, TWAP and copy executions.
        page = await orders(self.exchange, dict(
            order_id=order_id, symbol=None, product=None, source=None, status=None, start=None, end=None, before=None,
        ))
        if not page["items"]:
            raise APIError("not_found", "Order not found", 404)
        return page["items"][0]

    async def cancel(self, order_id: UUID, *, request_id: UUID | None = None) -> dict:
        if request_id is None:
            raise APIError("missing_request_id", "A cancellation requires a request ID")
        return await self.exchange.execute(request_id, {"action": "cancel", "id": str(order_id)})


def orders_for(exchange: Exchange, target: Literal["local"] | Venue, *, reviewed_key=None) -> OrderExecution:
    if target == "local":
        return LocalOrders(exchange)
    if target in ("binance", "okx"):
        from .connections import SandboxOrders

        # Deliberately pass no wallet, price source, or local matching engine.
        return SandboxOrders(exchange.session, exchange.user_id, target, reviewed_key)
    raise APIError("paper_only", "Only simulated orders are available")


TERMINAL = ("filled", "canceled", "rejected")


def merge_receipt(row, reply, quantity: str) -> None:
    """Reject cross-order, regressing and inconsistent fills before mutating either ledger."""
    if not reply.venue_order_id or row.venue_order_id and reply.venue_order_id != row.venue_order_id:
        raise ValueError("Mismatched venue order")
    previous = Decimal(row.filled or "0")
    filled = Decimal(reply.filled) if reply.filled is not None else previous
    size = Decimal(quantity)
    if (row.status in TERMINAL and (row.status != reply.status or filled != previous)
            or reply.status not in (*TERMINAL, "open", "partial", "cancel_pending")
            or not filled.is_finite() or not previous <= filled <= size
            or (reply.status == "filled") != (filled == size)
            or reply.status == "partial" and not 0 < filled < size
            or reply.status in ("open", "rejected") and filled):
        raise ValueError("Invalid cumulative fill")
    row.filled = reply.filled if reply.filled is not None else row.filled
    row.venue_order_id = reply.venue_order_id
    row.status = reply.status
