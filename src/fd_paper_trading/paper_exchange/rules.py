"""Cash calculations for the shared practice wallet, in virtual USDT."""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Literal, cast

from ..api.errors import APIError
from ..isolated_contract import IsolatedPosition, closing_pnl, liquidation_price, opening_amounts, unrealized_pnl
from .catalogue import FUTURES_FEE, LEVERAGES, MAINTENANCE, PAIRS, SPOT_FEE, Pair
from .models import Trade

ZERO = Decimal(0)
FUNDING_INTERVAL = 8 * 3600
FUNDING_RATE = Decimal("0.0001")  # positive classroom rate: longs pay shorts
CASH_STEP = Decimal("0.00000001")
# Fixed classroom tariffs, not an option pricing model or a market premium.
PREMIUM_RATES = {60: Decimal(".0005"), 300: Decimal(".001"), 900: Decimal(".002"), 3600: Decimal(".004")}


def cash(value: Decimal, *, debit: bool = False) -> Decimal:
    return value.quantize(CASH_STEP, rounding=ROUND_CEILING if debit else ROUND_FLOOR)


def number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def spot_cost(pair: Pair, price: Decimal, quantity: Decimal, buy: bool) -> tuple[Decimal, Decimal]:
    return spot_amount(price * quantity / pair.quote_per_usdt, buy)


def spot_amount(notional: Decimal, buy: bool) -> tuple[Decimal, Decimal]:
    fee = cash(notional * SPOT_FEE, debit=True)
    net = cash(notional + fee, debit=True) if buy else cash(notional - fee)
    return net, fee


def _position(side: str, size: Decimal, price: Decimal, leverage: int) -> IsolatedPosition:
    return IsolatedPosition(
        side=cast(Literal["long", "short"], side.lower()), quantity=size,
        entry_price=price, leverage=leverage,
        open_fee_rate=FUTURES_FEE, maintenance_margin_rate=MAINTENANCE,
    )


def contract(trade: Trade, size: Decimal | None = None) -> IsolatedPosition:
    assert trade.entry_price is not None and trade.leverage is not None
    return _position(trade.side, size if size is not None else trade.quantity, trade.entry_price, trade.leverage)


def threshold(trade: Trade) -> Decimal | None:
    """Recompute the isolated threshold after a top-up or funding transfer."""
    position = contract(trade)
    if not (trade.plan or {}).get("adjusted"):
        return liquidation_price(position)
    with localcontext() as context:
        context.prec = 64
        margin = trade.collateral * PAIRS[trade.symbol].quote_per_usdt / trade.quantity
        if trade.side == "SHORT":
            return (trade.entry_price + margin) / (1 + MAINTENANCE)
        if trade.entry_price > margin:
            return (trade.entry_price - margin) / (1 - MAINTENANCE)
    return None


def liquidation_preview(bid: Decimal, ask: Decimal) -> dict:
    """The linear threshold is independent of position size. Use actual executable sides."""
    return {
        side: {
            str(leverage): number(liquidation_price(_position(side, Decimal(1), price, leverage)))
            for leverage in LEVERAGES
        }
        for side, price in (("LONG", ask), ("SHORT", bid))
    }


def margin_cost(trade: Trade) -> tuple[Decimal, Decimal]:
    rate = PAIRS[trade.symbol].quote_per_usdt
    amounts = opening_amounts(contract(trade))
    return cash(amounts.initial_margin / rate, debit=True), cash(amounts.open_fee / rate, debit=True)


def futures_value(trade: Trade, mark: Decimal) -> Decimal:
    movement = unrealized_pnl(contract(trade), mark) / PAIRS[trade.symbol].quote_per_usdt
    return max(ZERO, cash(trade.collateral + movement))


def futures_payout(trade: Trade, price: Decimal, size: Decimal, margin: Decimal) -> tuple[Decimal, Decimal]:
    rate = PAIRS[trade.symbol].quote_per_usdt
    amounts = closing_pnl(contract(trade, size), price, close_fee_rate=FUTURES_FEE)
    proceeds = max(ZERO, cash(margin + amounts.gross_pnl / rate))
    fee = min(proceeds, cash(amounts.close_fee / rate, debit=True))
    return proceeds - fee, fee


def option_terms(
    pair: Pair, mark: Decimal, quantity: Decimal, side: str, duration: int, offset: int,
) -> tuple[Decimal, Decimal]:
    # Only long, at- or out-of-the-money European contracts. Premium includes
    # at least one tick even on low-priced instruments with a coarse price step.
    strike = mark + pair.price(offset) * (1 if side == "CALL" else -1)
    if strike <= 0:
        raise APIError("invalid_strike", "Invalid strike price")
    premium = max(pair.price_step, mark * PREMIUM_RATES[duration])
    return strike, cash(premium * quantity / pair.quote_per_usdt, debit=True)


def option_payout(trade: Trade, mark: Decimal) -> Decimal:
    assert trade.strike is not None
    difference = mark - trade.strike if trade.side == "CALL" else trade.strike - mark
    return cash(max(ZERO, difference) * trade.quantity / PAIRS[trade.symbol].quote_per_usdt)
