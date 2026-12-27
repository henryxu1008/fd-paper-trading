"""Pending amendment lifecycle shared by dispatch and later receipt reconciliation."""
from decimal import Decimal
from uuid import UUID

from . import access
from .order_receipts import TERMINAL, merge_receipt
from .venue_errors import require
from .venue_models import Amendment
from .venue_native_wire import LimitReport


def pending(order):
    return (order.routing or {}).get("pending")


def candidate(order, params):
    return dict(order.fields, price=params["price"], quantity=params["quantity"])


async def _attempt(db, order):
    update = pending(order)
    require(update, "conflict")
    attempt = await db.get(Amendment, (order.owner, UUID(update["request_id"])), with_for_update=True)
    require(attempt and attempt.status == "pending" and attempt.target == order.request_id, "conflict")
    return attempt


async def not_sent(db, order):
    """Resolve only a local refusal. A failed read after a write must remain pending."""
    attempt = await _attempt(db, order)
    attempt.status, attempt.resolved_at = "not_sent", access.now()
    order.routing = {key: value for key, value in order.routing.items() if key != "pending"} or None


async def settle(db, order, reply: LimitReport):
    """Only an observed effective size or a terminal original can resolve an ambiguous amendment."""
    route = dict(order.routing)
    attempt = await _attempt(db, order)
    require(isinstance(reply, LimitReport), "unconfirmed")

    def matches(terms):
        return Decimal(reply.price) == Decimal(terms["price"]) and Decimal(reply.quantity) == Decimal(terms["quantity"])

    applied = matches(attempt.proposed)
    require(applied or matches(attempt.previous), "unconfirmed")
    # Validate the fill and original native ID before changing either the
    # effective terms or the amendment journal.
    merge_receipt(order, reply.order, reply.quantity)
    if not applied and order.status not in TERMINAL:
        order.status = "unknown"
        return
    if applied:
        route.setdefault("original", order.fields)
        order.fields = candidate(order, attempt.proposed)
        route["amended"] = True
    del route["pending"]
    order.routing = route or None
    attempt.status = "confirmed" if applied else "superseded"
    attempt.resolved_at = access.now()
