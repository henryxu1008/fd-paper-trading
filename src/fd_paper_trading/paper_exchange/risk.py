"""Perpetual practice limits and the shared cross-margin pool.

The amount locked at order entry stays on the lot. The pool additionally backs
all cross lots with unreserved trading cash, never other assets or plan budgets.
"""

from collections import defaultdict
from decimal import Decimal
from functools import cached_property
from uuid import UUID

from ..errors import APIError
from .catalogue import MAINTENANCE, PAIRS
from .models import Trade
from .rules import CASH_STEP, FUNDING_RATE, ZERO, cash, futures_value, is_cross, number, threshold

# Local teaching parameter, independent of the user's what-if scenario.
STRESS_PCT = Decimal(5)
_TIERS = (
    (Decimal("50000"), 100, MAINTENANCE),
    (Decimal("250000"), 50, Decimal("0.01")),
    (Decimal("1000000"), 20, Decimal("0.025")),
)


def tiers() -> list[dict]:
    return [{"limit": number(limit), "max_leverage": leverage, "maintenance_rate": number(rate)}
            for limit, leverage, rate in _TIERS]


def funding_rate(book: dict | None) -> Decimal:
    """Simulated funding based on the published top-of-book size imbalance.

    Quotes are immutable samples. Local fills never affect the rate applied to
    another lot or another user. Empty books have no executable settlements.
    """
    if not book or not book.get("bids") or not book.get("asks"):
        return FUNDING_RATE
    bid, ask = (Decimal(str(book[side][0]["quantity"])) for side in ("bids", "asks"))
    pressure = (bid - ask) / (bid + ask) if bid + ask else ZERO
    return (FUNDING_RATE * (1 + 4 * pressure)).quantize(CASH_STEP)


def exposure(trade: Trade) -> Decimal:
    price = trade.entry_price or trade.limit_price or Decimal(trade.plan["stop_price"])
    return price * trade.quantity / PAIRS[trade.symbol].quote_per_usdt


def admit(trades: list[Trade], trade: Trade, notional: Decimal) -> None:
    """Validate at reservation and at fill. A short limit may fill above its limit."""
    trade.plan = {"position_mode": "hedge", "margin_mode": "isolated", **(trade.plan or {})}
    leverage = trade.leverage
    for other in trades:
        if (other.id == trade.id or other.symbol != trade.symbol or other.product != "futures"
                or other.status not in ("PENDING", "ACTIVE")):
            continue
        plan = other.plan or {}
        if (plan.get("margin_mode", "isolated") != trade.plan["margin_mode"]
                or plan.get("position_mode", "hedge") != trade.plan["position_mode"]):
            raise APIError("mode_locked", "Close positions and cancel orders before changing modes", 409)
        if trade.plan["position_mode"] == "one_way" and trade.side != other.side:
            raise APIError("opposite_position", "Exit the opposite side before opening in one-way mode", 409)
        notional += exposure(other)
        leverage = max(leverage, other.leverage)
    for limit, maximum, rate in _TIERS:
        if notional <= limit and leverage <= maximum:
            # An existing lot's risk terms are never retroactively changed.
            trade.plan = {**trade.plan, "maintenance_rate": number(max(
                rate, Decimal(trade.plan.get("maintenance_rate", MAINTENANCE))))}
            return
    raise APIError("risk_limit", "The quantity or leverage exceeds this symbol's risk tier", 409)


def cross_lots(trades):
    return [t for t in trades if t.status == "ACTIVE" and is_cross(t)]


def maintenance(trade: Trade, mark: Decimal) -> Decimal:
    return mark * trade.quantity * Decimal((trade.plan or {}).get("maintenance_rate", MAINTENANCE)) / (
        PAIRS[trade.symbol].quote_per_usdt)


def isolated_breach(trade: Trade, mark: Decimal) -> bool:
    """Use the same inclusive mark boundary for matching and read-only scenarios."""
    edge = threshold(trade)
    return edge is not None and (mark <= edge if trade.side == "LONG" else mark >= edge)


def margin_warning(equity: Decimal, required: Decimal) -> bool:
    """Maintenance consumes at least 80% of a position or pool's equity."""
    return equity * 8 <= required * 10


class Pool:
    """Value and maintain the pool using each symbol's last observed mark."""

    def __init__(self, cash_balance: Decimal, lots: list[Trade], marks: dict[str, Decimal],
                 *, values: dict[UUID, Decimal] | None = None, stale: bool = False):
        self.stale = stale
        self.cash_balance = cash_balance
        self.equity = cash_balance
        self.maintenance = ZERO
        self.collateral = ZERO
        self.offset = ZERO
        self.marks = marks
        self.slope = defaultdict(Decimal)
        self.exiting = False
        for t in lots:
            mark = marks[t.symbol]
            self.equity += futures_value(t, mark) if values is None else values[t.id]
            self.maintenance += maintenance(t, mark)
            self.collateral += t.collateral
            self.offset += Decimal(t.plan.get("cross_offset", "0"))
            self.exiting |= t.plan.get("exit") == "LIQUIDATED"
            side = 1 if t.side == "LONG" else -1
            rate = Decimal(t.plan["maintenance_rate"])
            self.slope[t.symbol] += (side - rate) * t.quantity / PAIRS[t.symbol].quote_per_usdt
        self.buffer = self.equity - self.maintenance

    @cached_property
    def stress_losses(self) -> dict[str, Decimal]:
        """Each symbol moves independently against its net maintenance surplus.

        Aggregate both sides before taking abs. Opposite symbols never offset.
        Round each requirement up so its breakdown adds to the reserved total.
        """
        return {symbol: cash(abs(slope) * self.marks[symbol] * STRESS_PCT / 100, debit=True)
                for symbol, slope in self.slope.items()}

    @cached_property
    def stress_reserve(self) -> Decimal:
        return sum(self.stress_losses.values(), ZERO)

    @cached_property
    def portfolio_margin(self) -> Decimal:
        return max(self.collateral, cash(self.maintenance, debit=True) + self.stress_reserve)

    @property
    def free(self) -> Decimal:
        # Protect both the original collateral and the independent shock.
        # This is a cash-release rule. Replay still liquidates at buffer <= 0.
        if not self.slope:
            return self.cash_balance
        if self.stale or self.exiting:
            return ZERO
        return max(ZERO, min(self.cash_balance, cash(self.buffer - CASH_STEP),
                             self.equity - self.portfolio_margin))

    def protection(self) -> dict:
        return {
            "spendable": number(self.free), "stale": self.stale,
            "cross_collateral": number(self.collateral), "stress_pct": number(STRESS_PCT),
            "stress_reserve": number(self.stress_reserve), "portfolio_margin": number(self.portfolio_margin),
            "stress_deficit": number(max(ZERO, self.portfolio_margin - self.equity)),
        }

    @cached_property
    def edges(self) -> dict[str, Decimal | None]:
        # A replay searching only for a breach need not calculate any edges.
        result = {}
        for symbol, sensitivity in self.slope.items():
            edge = self.marks[symbol] - self.buffer / sensitivity if sensitivity else ZERO
            result[symbol] = edge if edge > 0 else None
        return result

    def ratio(self) -> Decimal:
        return cash(100 * self.maintenance / self.equity) if self.equity > 0 else Decimal(100)


def cross_pool(exchange, wallet, trades, now: int) -> Pool | None:
    """A command needs one cross-only snapshot per distinct wallet state."""
    lots = cross_lots(trades)
    if not lots:
        return None
    frames = {symbol: exchange.frame(symbol, now) for symbol in {t.symbol for t in lots}}
    marks = {symbol: frame.checked_mark() for symbol, frame in frames.items()}
    return Pool(wallet.available, lots, marks, stale=any(not f.usable(now) for f in frames.values()))


def summary(exchange, wallet, trades, now: int, *, values: dict[UUID, Decimal] | None = None) -> dict:
    per_symbol = defaultdict(Decimal)
    marks = {}
    rates = {}
    isolated_margin = notional = required = ZERO
    stale = warning = False
    lots = cross_lots(trades)
    for trade in trades:
        if trade.product != "futures" or trade.status not in ("ACTIVE", "PENDING"):
            continue
        per_symbol[trade.symbol] += exposure(trade)
        frame = exchange.frame(trade.symbol, now)
        if trade.symbol not in rates:
            rates[trade.symbol] = number(funding_rate(frame.book))
        if trade.status != "ACTIVE":
            continue
        mark = marks[trade.symbol] = frame.checked_mark()
        notional += mark * trade.quantity / PAIRS[trade.symbol].quote_per_usdt
        if is_cross(trade):
            stale |= not frame.usable(now)
        else:
            mm = maintenance(trade, mark)
            required += mm
            isolated_margin += trade.collateral
            value = futures_value(trade, mark) if values is None else values[trade.id]
            warning |= margin_warning(value, mm)
    pool = Pool(wallet.available, lots, marks, values=values, stale=stale)
    required += pool.maintenance
    ratio = pool.ratio() if lots else None
    return {
        "funding_rates": rates, "cross_equity": number(pool.equity),
        "cross_maintenance": number(cash(pool.maintenance, debit=True)),
        "cross_ratio": number(ratio), "isolated_margin": number(isolated_margin), "cross_offset": number(pool.offset),
        "maintenance": number(cash(required, debit=True)), "notional": number(cash(notional)),
        **pool.protection(),
        "warning": warning or pool.exiting or stale or (ratio is not None and margin_warning(pool.equity, pool.maintenance)),
        "exposure": {key: number(cash(value, debit=True)) for key, value in per_symbol.items()},
        "edges": {key: number(value) for key, value in pool.edges.items()},
    }


def position(trade: Trade, metrics: dict) -> dict:
    plan = trade.plan or {}
    result = {
        "margin_mode": plan.get("margin_mode", "isolated"), "position_mode": plan.get("position_mode", "hedge"),
        "maintenance_rate": plan.get("maintenance_rate", number(MAINTENANCE)),
        "funding_rate": metrics["funding_rates"][trade.symbol],
    }
    if is_cross(trade) and trade.status == "ACTIVE":
        result["liquidation_price"] = metrics["edges"].get(trade.symbol)
        result["cross_offset"] = plan.get("cross_offset", "0")
    return result


def settle(wallet, trade, trades, payout: Decimal, rest: Decimal) -> tuple[Decimal, Decimal]:
    """Consume cash before drawing from collateral held by another cross lot.

    Outstanding offsets are already-realized losses and cannot be counted again.
    Only the final exit can cap a deficit after a gap through the entire pool.
    """
    bridged = Decimal(trade.plan.get("cross_offset", "0"))
    trade.plan = {**trade.plan, "cross_offset": "0"}
    payout -= bridged
    if wallet.available + payout >= 0:
        return payout, ZERO
    shortfall = -wallet.available - payout
    next_lot = trade if rest else next((t for t in cross_lots(trades) if t != trade), None)
    if next_lot is None:
        return -wallet.available, shortfall
    offset = Decimal(next_lot.plan.get("cross_offset", "0")) + shortfall
    next_lot.plan = {**next_lot.plan, "cross_offset": number(offset)}
    return -wallet.available, ZERO
