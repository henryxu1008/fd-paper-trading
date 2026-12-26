"""One owner's external portfolio. Pure Decimal accounting, no exchange or order clients."""
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_UP, localcontext
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..strategy.run_stats import max_drawdown
from .venue_book import money, valuation

Limit = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?$")]
ZERO = Decimal(0)
CENT_FRACTION = Decimal("0.00000001")


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    max_gross: Limit
    max_pending: Limit
    max_orders: int = Field(ge=1, le=10000)
    max_daily: Limit
    max_auto: Limit
    max_drawdown_pct: Limit

    @model_validator(mode="after")
    def check(self):
        if (min(Decimal(n) for n in self.model_dump().values()) <= 0
                or Decimal(self.max_drawdown_pct) > 100 or Decimal(self.max_auto) > Decimal(self.max_daily)):
            raise ValueError("Use positive caps, with automation inside the daily budget")
        return self


@dataclass
class Portfolio:
    capacity: Decimal
    accounts: int
    limits: Limits | None = None
    peak: Decimal = ZERO
    equity: Decimal = ZERO
    spot: Decimal = ZERO
    swaps: Decimal = ZERO
    pending: Decimal = ZERO
    orders: int = 0
    daily: Decimal = ZERO
    auto: Decimal = ZERO
    allocated: Decimal = ZERO
    reserved: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    reasons: set[str] = field(default_factory=set)
    contracts: dict = field(default_factory=dict)
    symbols: dict = field(default_factory=lambda: defaultdict(Decimal))
    _valued_accounts: int = field(default=0, init=False)

    @property
    def gross(self):
        return self.spot + self.swaps + self.pending

    @property
    def equity_ready(self):
        # Equity comes from reconciled balances. Margin and order restrictions
        # can block new trades without invalidating a balance valuation.
        return self.accounts > 0 and self._valued_accounts == self.accounts

    @property
    def drawdown(self):
        # The same Decimal peak-to-trough routine as the backtester.
        return max_drawdown([self.peak, self.equity]) * 100 if self.peak else ZERO

    def mark(self, binding, snapshot, *, current):
        if not snapshot or "balances" not in snapshot:
            self.reasons.add("stale")
            return
        if not current:
            self.reasons.add("stale")
        total, missing = valuation(snapshot["balances"])
        self.equity += total
        if missing:
            self.reasons.add("unpriced")
        elif current:
            self._valued_accounts += 1
        for row in snapshot["balances"]:
            if row["asset"] != "USDT":
                value = Decimal(row["total"]) * Decimal(row["price"] or "0")
                self.spot += value
                self.symbols[row["asset"]] += value
        for row in snapshot["instruments"]:
            if row["product"] == "swap":
                key = (binding, row["symbol"])
                size = Decimal(row["contract_size"])
                if self.contracts.setdefault(key, size) != size:
                    self.reasons.add("unpriced")
        for row in snapshot["positions"]:
            symbol = row["symbol"]
            size = self.contracts.get((binding, symbol), ZERO)
            quote = Decimal(row.get("mark_price") or "0")
            value = max(Decimal(row.get("notional") or "0"), Decimal(row["quantity"]) * size * quote)
            if not value or not quote:
                self.reasons.add("unpriced")
            if Decimal(row.get("margin_ratio") or "0") <= Decimal("1.2"):
                self.reasons.add("margin")
            self.swaps += value
            self.symbols[symbol.removesuffix("USDT")] += value

    def pending_order(self, symbol, value):
        self.orders += 1
        self.pending += value
        self.symbols[symbol.removesuffix("USDT")] += value

    def imported(self, binding, event):
        factor = self.contracts.get((binding, event["symbol"])) if event["product"] == "swap" else 1
        qty = Decimal(event.get("quantity") or "0")
        price = Decimal(event.get("price") or "0")
        left = qty - Decimal(event.get("filled") or "0")
        if event["status"] == "unknown" or not factor or not price or not 0 < left <= qty:
            self.reasons.add("uncertain")
        value = (max(ZERO, left) * price * (factor or 0)).quantize(CENT_FRACTION, rounding=ROUND_UP)
        self.pending_order(event["symbol"], value)

    @property
    def daily_cap(self):
        return min(self.capacity, Decimal(self.limits.max_daily)) if self.limits else self.capacity

    @property
    def auto_cap(self):
        return min(self.daily_cap, Decimal(self.limits.max_auto)) if self.limits else self.daily_cap

    @property
    def pending_cap(self):
        return Decimal(self.limits.max_pending) if self.limits else self.capacity

    def breach(self, *, new=ZERO, automatic=False, allocation=ZERO):
        """Include the proposed reservation exactly once. No credit for hypothetical offsetting trades."""
        with localcontext() as ctx:
            ctx.prec = 110
            cap = self.limits
            failures = set(self.reasons)
            if cap and self.equity_ready and self.drawdown >= Decimal(cap.max_drawdown_pct):
                failures.add("drawdown")
            if cap and self.gross + new > Decimal(cap.max_gross):
                failures.add("gross")
            if self.pending + new > self.pending_cap:
                failures.add("pending")
            if cap and self.orders + int(new > 0) > cap.max_orders:
                failures.add("order_count")
            # Automatic orders consume their own grant. Manual ones may only
            # spend unallocated room. Check both the spend and the promises.
            reserved = self.allocated + allocation
            if self.daily + max(new, reserved + (ZERO if automatic else new)) > self.daily_cap:
                failures.add("daily")
            if self.auto + max(new if automatic else ZERO, reserved) > self.auto_cap:
                failures.add("auto")
            return sorted(failures)

    def public(self):
        with localcontext() as ctx:
            ctx.prec = 110
            values = dict(equity=self.equity, spot=self.spot, swaps=self.swaps, pending=self.pending,
                          gross=self.gross, daily=self.daily, auto=self.auto, allocated=self.allocated,
                          peak=self.peak, drawdown_pct=self.drawdown, capacity=self.capacity)
            slots_full = self.limits and self.orders >= self.limits.max_orders
            available = [self.daily_cap - self.daily - self.allocated, self.pending_cap - self.pending]
            if self.limits:
                available.append(Decimal(self.limits.max_gross) - self.gross)
            reasons = self.breach()
            room = ZERO if slots_full or reasons else max(ZERO, min(available))
            return dict(accounts=self.accounts, orders=self.orders, reasons=reasons, manual_room=money(room),
                        equity_ready=self.equity_ready, limits=self.limits.model_dump() if self.limits else None,
                        effective_limits=dict(max_daily=money(self.daily_cap), max_auto=money(self.auto_cap),
                                              max_pending=money(self.pending_cap)),
                        symbols={asset: money(n) for asset, n in sorted(self.symbols.items()) if n},
                        **{k: money(v) for k, v in values.items()})
