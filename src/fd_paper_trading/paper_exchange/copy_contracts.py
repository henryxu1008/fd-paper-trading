"""Accounting primitives for isolated, capped paper copies.

The matching and replay sides share the manual contract rules. Lots are
keyed only by follower-local numbers. Source keys stay in the private cursor.
"""
from decimal import ROUND_DOWN, Decimal

from .catalogue import FUTURES_FEE, PAIRS, QUANTITY_STEP
from .matching import average_price
from .models import Trade
from .rules import (
    CASH_STEP, ZERO, close_amounts, funding_change, futures_value, margin_cost, next_funding, number, threshold,
)


def sized(symbol, cap, leverage, worst):
    """Round down with room for both separately rounded debits."""
    notional = max(ZERO, cap - CASH_STEP * 2) / (1 / Decimal(leverage) + FUTURES_FEE)
    return (notional * PAIRS[symbol].quote_per_usdt / worst).quantize(QUANTITY_STEP, rounding=ROUND_DOWN)


def position(symbol, lot):
    return Trade(symbol=symbol, product="futures", side=lot["side"], status="ACTIVE",
                 leverage=lot["leverage"], entry_price=Decimal(lot["entry_price"]),
                 collateral=Decimal(lot["margin"]), quantity=Decimal(lot["quantity"]),
                 fee=Decimal(lot["fee"]), plan={"adjusted": True})


def opened(symbol, side, leverage, size, price, at):
    # The plan's 10,000 USDT budget and 5x ceiling stay in the lowest tier.
    lot = dict(side=side, leverage=leverage, quantity=number(size), entry_price=number(price),
               fee="0", margin="0", funding="0", next_funding=next_funding(at))
    margin, fee = margin_cost(position(symbol, lot))
    return dict(lot, margin=number(margin), fee=number(fee)), margin, fee


def reduced(symbol, lot, size, price):
    trade = position(symbol, lot)
    if not ZERO < size <= trade.quantity:
        raise ValueError("Invalid copy lot reduction")
    funding = Decimal(lot["funding"])
    result = close_amounts(trade, price, size, quantity=trade.quantity, collateral=trade.collateral,
                           opening_fee=trade.fee, funding=funding)
    if trade.quantity == size:
        return None, result
    return dict(lot, quantity=number(trade.quantity - size), margin=number(trade.collateral - result.margin),
                fee=number(trade.fee - result.opening_fee), funding=number(funding - result.funding)), result


def funded(symbol, lot, mark, rate, at):
    if at < lot["next_funding"]:
        raise ValueError("Duplicate funding on copy")
    trade = position(symbol, lot)
    change = funding_change(trade, mark, rate)
    return dict(lot, margin=number(trade.collateral + change), funding=number(Decimal(lot["funding"]) + change),
                next_funding=next_funding(at)), change


def update(plan, lots):
    plan.quantity = sum((Decimal(l["quantity"]) for l in lots.values()), ZERO)
    plan.cost_basis = sum((Decimal(l["margin"]) for l in lots.values()), ZERO)
    gross = sum((Decimal(l["entry_price"]) * Decimal(l["quantity"]) for l in lots.values()), ZERO)
    plan.avg_price = average_price(gross, plan.quantity) if plan.quantity else ZERO


def value(plan, mark):
    return sum((futures_value(position(plan.symbol, lot), mark)
                for lot in plan.spec["contracts"].values()), plan.cash)


def summary(plan, mark):
    result = []
    for slot, lot in plan.spec["contracts"].items():
        trade = position(plan.symbol, lot)
        result.append(dict(lot, slot=slot, equity=number(futures_value(trade, mark)),
                           liquidation_price=number(threshold(trade))))
    return result
