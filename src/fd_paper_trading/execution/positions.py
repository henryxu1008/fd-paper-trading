"""Average-cost position arithmetic shared by paper venues."""

from decimal import Decimal
from typing import Protocol


class AveragePosition(Protocol):
    quantity: Decimal
    avg_price: Decimal
    realized_pnl: Decimal


def apply_average_fill(
    position: AveragePosition, side: str, qty: Decimal, price: Decimal,
    realized: Decimal | None = None,
) -> Decimal:
    """Maintain the averaged position from a fill; return the realized amount.

    ``realized`` is supplied by the caller when it computed PnL from lots
    (the authoritative figure); this method still maintains ``quantity`` and
    ``avg_price`` for the positions view, and adds the realized amount to the
    lifetime accumulator. When ``realized`` is None (no lots, legacy path) it
    falls back to the average-cost arithmetic, matching the pre-lot behaviour.
    """
    signed = qty if side == "BUY" else -qty
    old_qty = position.quantity
    old_avg = position.avg_price

    if old_qty == 0:
        position.quantity = signed
        position.avg_price = price
        if realized:
            position.realized_pnl += realized
        return realized or Decimal("0")

    same_direction = (old_qty > 0) == (signed > 0)
    if same_direction:
        new_qty = old_qty + signed
        position.avg_price = (abs(old_qty) * old_avg + qty * price) / abs(new_qty)
        position.quantity = new_qty
        return Decimal("0")

    # Reducing / closing / flipping.
    closing = min(qty, abs(old_qty))
    new_qty = old_qty + signed
    if abs(signed) > abs(old_qty):
        position.avg_price = price  # flipped to the other side
    position.quantity = new_qty
    if realized is None:
        realized = (price - old_avg) * closing * (1 if old_qty > 0 else -1)
    position.realized_pnl += realized
    return realized
