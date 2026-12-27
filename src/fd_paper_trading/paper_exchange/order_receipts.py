"""Validate cumulative order receipts before either execution path mutates its ledger."""
from decimal import Decimal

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
