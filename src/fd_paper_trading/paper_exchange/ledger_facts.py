"""Decimal representation and ledger categories shared by matching and analysis."""
from decimal import Decimal

ZERO = Decimal(0)
PRICE_STEP = Decimal("0.000000000001")
CASH_PATTERN = r"^-?[0-9]{1,22}([.][0-9]{1,8})?$"
SPOT_COPIES = ("COPY_BUY", "COPY_SELL")
COPY_FILLS = (*SPOT_COPIES, "COPY_OPEN", "COPY_CLOSE")
ORDER_FILLS = ("BUY", "SELL", "OPEN", "PREMIUM", *COPY_FILLS)
FILLS = {
    *ORDER_FILLS, "CLOSED", "PARTIAL_CLOSE", "TAKE_PROFIT", "STOP_LOSS", "TRAILING", "EXPIRED", "LIQUIDATED",
}
SETTLEMENTS = FILLS - {"BUY", "OPEN", "PREMIUM", "COPY_BUY", "COPY_OPEN"}


def number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")
