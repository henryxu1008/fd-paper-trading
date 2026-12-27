"""Select an execution boundary from the authenticated route, never from an order body."""
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from ..errors import APIError
from .connections import SandboxOrders
from .order_receipts import TERMINAL, merge_receipt
from .review import orders
from .service import Exchange
from .venue_adapter import Venue

# Keep existing Python consumers on the same receipt rules as both adapters.
__all__ = ["LocalOrders", "OrderExecution", "TERMINAL", "Venue", "merge_receipt", "orders_for"]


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
        # Deliberately pass no wallet, price source, or local matching engine.
        return SandboxOrders(exchange.session, exchange.user_id, target, reviewed_key)
    raise APIError("paper_only", "Only simulated orders are available")
