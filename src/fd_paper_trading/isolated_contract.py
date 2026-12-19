"""Single-position linear isolated-margin arithmetic for simulation only.

Prices and money use one quote currency. Quantity is in base units, with a
contract multiplier of one. Nothing in this module places or settles trades.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext
from typing import Literal

PositionSide = Literal["long", "short"]

# At most 24 significant digits per input keeps the trigger arithmetic exact.
# Division uses a fixed precision, with no currency/tick quantization and
# no dependency on the caller's Decimal context.
_SIM_CONTEXT = Context(
    prec=64, rounding=ROUND_HALF_EVEN, Emin=-999, Emax=999,
    capitals=1, clamp=0, flags=[], traps=[DivisionByZero, InvalidOperation, Overflow],
)
_ONE = Decimal(1)


def _finite_input(name: str, value: Decimal) -> None:
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or value.as_tuple().exponent < -12
        or value.adjusted() >= 12
    ):
        raise ValueError(f"{name} must be a finite Decimal with at most 12 whole and 12 fractional digits")


def _positive(name: str, value: Decimal) -> None:
    _finite_input(name, value)
    if value <= 0:
        raise ValueError(f"{name} must be positive")


def _rate(name: str, value: Decimal) -> None:
    _finite_input(name, value)
    if not 0 <= value < 1:
        raise ValueError(f"{name} must be at least zero and less than one")


@dataclass(frozen=True, slots=True, kw_only=True)
class IsolatedPosition:
    side: PositionSide
    quantity: Decimal
    entry_price: Decimal
    leverage: int
    open_fee_rate: Decimal
    maintenance_margin_rate: Decimal

    def __post_init__(self) -> None:
        if self.side not in ("long", "short"):
            raise ValueError("side must be long or short")
        _positive("quantity", self.quantity)
        _positive("entry_price", self.entry_price)
        if type(self.leverage) is not int or not 1 <= self.leverage <= 100:
            raise ValueError("leverage must be an integer from 1 to 100")
        _rate("open_fee_rate", self.open_fee_rate)
        _rate("maintenance_margin_rate", self.maintenance_margin_rate)
        with localcontext(_SIM_CONTEXT):
            if self.maintenance_margin_rate * self.leverage >= _ONE:
                raise ValueError("maintenance margin must be strictly below initial margin at entry")


@dataclass(frozen=True, slots=True)
class OpeningAmounts:
    initial_margin: Decimal
    open_fee: Decimal
    required_collateral: Decimal


@dataclass(frozen=True, slots=True)
class ClosingPnL:
    gross_pnl: Decimal
    open_fee: Decimal
    close_fee: Decimal
    realized_pnl: Decimal


def opening_amounts(position: IsolatedPosition) -> OpeningAmounts:
    """Return initial margin plus the separate fee due at the opening fill."""
    with localcontext(_SIM_CONTEXT):
        notional = position.entry_price * position.quantity
        initial_margin = notional / position.leverage
        open_fee = notional * position.open_fee_rate
        return OpeningAmounts(initial_margin, open_fee, initial_margin + open_fee)


def _signed_move(position: IsolatedPosition, price: Decimal) -> Decimal:
    if position.side == "long":
        return price - position.entry_price
    return position.entry_price - price


def unrealized_pnl(position: IsolatedPosition, mark_price: Decimal) -> Decimal:
    """Return mark-to-market P&L excluding fees."""
    _positive("mark_price", mark_price)
    with localcontext(_SIM_CONTEXT):
        return _signed_move(position, mark_price) * position.quantity


def closing_pnl(
    position: IsolatedPosition, exit_price: Decimal, *, close_fee_rate: Decimal
) -> ClosingPnL:
    """Describe a supplied full close, not execution or liquidation settlement.

    The net result is for the whole round trip. If the open fee was already
    booked, a close-time ledger entry would use gross P&L minus close fee only.
    """
    _positive("exit_price", exit_price)
    _rate("close_fee_rate", close_fee_rate)
    with localcontext(_SIM_CONTEXT):
        gross = _signed_move(position, exit_price) * position.quantity
        open_fee = position.entry_price * position.quantity * position.open_fee_rate
        close_fee = exit_price * position.quantity * close_fee_rate
        return ClosingPnL(gross, open_fee, close_fee, gross - open_fee - close_fee)


def liquidation_price(position: IsolatedPosition) -> Decimal | None:
    """Return the indicative mark threshold, or None if no positive one exists."""
    leverage = position.leverage
    rate = position.maintenance_margin_rate
    with localcontext(_SIM_CONTEXT):
        if position.side == "long":
            if leverage == 1:
                return None
            return (position.entry_price * (leverage - 1)) / (leverage * (_ONE - rate))
        return (position.entry_price * (leverage + 1)) / (leverage * (_ONE + rate))


def is_liquidatable(position: IsolatedPosition, mark_price: Decimal) -> bool:
    """Test equity <= maintenance at a positive mark without dividing."""
    _positive("mark_price", mark_price)
    with localcontext(_SIM_CONTEXT):
        leverage = position.leverage
        # Multiply both sides of the test by leverage/quantity. This avoids
        # rounding the trigger, even when the display threshold is repeating.
        scaled_equity = position.entry_price + leverage * _signed_move(position, mark_price)
        scaled_maintenance = leverage * mark_price * position.maintenance_margin_rate
        return scaled_equity <= scaled_maintenance
