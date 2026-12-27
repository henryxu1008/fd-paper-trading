"""Decimal representation and ledger categories shared by matching and analysis."""
from decimal import Decimal

ZERO = Decimal(0)
PRICE_STEP = Decimal("0.000000000001")
COPY_FILLS = ("COPY_BUY", "COPY_SELL")
ORDER_FILLS = ("BUY", "SELL", "OPEN", "PREMIUM", *COPY_FILLS)
FILLS = {
    *ORDER_FILLS, "CLOSED", "PARTIAL_CLOSE", "TAKE_PROFIT", "STOP_LOSS", "TRAILING", "EXPIRED", "LIQUIDATED",
}


def number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")
