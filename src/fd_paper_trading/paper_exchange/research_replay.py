"""Spot simulation for the research lab. No I/O, jobs, custom code, or live orders."""

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal

from ..errors import APIError
from ..execution.costs import BPS, CostModel, CostTotals, accumulate, apply_costs
from ..execution.positions import apply_average_fill
from ..marketdata.provider import Bar
from ..strategy import indicators
from ..strategy.ctx import Signal, StrategyContext
from ..strategy.templates import DcaEvaluator, make_evaluator
from .catalogue import QUANTITY_STEP, TIMEFRAMES
from .ledger_facts import ZERO
from .strategy_parameters import PARAM_LIMITS


@dataclass
class _Account:
    cash: Decimal
    quantity: Decimal = ZERO
    avg_price: Decimal = ZERO
    realized_pnl: Decimal = ZERO
    pending: dict[int, tuple[int, Signal]] = field(default_factory=dict)


class _Context(StrategyContext):
    """Only the current causal RSI/MACD value is visible to the template."""

    def __init__(self, bars, account, value):
        super().__init__(bars, account.quantity, account.cash)
        self.value = value

    def rsi(self, n=14):
        return self.value

    def macd(self, fast=12, slow=26, signal=9):
        return self.value


def _recursive_indicator(template: str, params: dict, rows: list[Bar]) -> list:
    if template == "rsi_reversion":
        return indicators.rsi_series([float(b.close) for b in rows], params["period"])
    if template == "macd_cross":
        return indicators.macd_series([float(b.close) for b in rows], params["fast"],
                                      params["slow"], params["signal"])
    return [None] * len(rows)


class Replay:
    """Equal initial allocations. Validation windows share positions and queued orders."""

    def __init__(self, settings: dict, series: dict[str, list[Bar]], *, record: bool, weight_pct: int = 100):
        self.template = settings["template"]
        self.step = TIMEFRAMES[settings["timeframe"]]
        self.delay = settings["delay_bars"]
        # Reserve one budget and volume allowance per member. Training and
        # evaluation obey the same cap even if all members trade the same bar.
        weight = Decimal(weight_pct) / 100
        self.fraction = Decimal(str(settings["participation_pct"])) / 100 * weight
        self.costs = CostModel(enabled=True, commission_rate=Decimal(str(settings["fee_bps"])) / BPS,
                               slippage_bps=Decimal(str(settings["slippage_bps"])), stamp_tax_rate=ZERO)
        self.series = series
        self.initial = Decimal(settings["budget"]) * weight
        self.allocation = self.initial / len(settings["symbols"])
        self.accounts = {symbol: _Account(self.allocation) for symbol in settings["symbols"]}
        self.totals = CostTotals()
        self.partial = self.rejected = 0
        self.record = record
        self.trades: list[dict] = []

    def sizes(self, params: dict) -> dict[str, Decimal]:
        # The same reference prices are known before every candidate and test window.
        first = next(iter(self.accounts))
        size = Decimal(str(params["quantity"]))
        value = size * self.series[first][0].open
        sizes = {}
        for symbol in self.accounts:
            price = self.series[symbol][0].open
            raw = size if symbol == first else value / price
            if raw > PARAM_LIMITS[self.template]["quantity"]["maximum"]:
                raise APIError("invalid_strategy", "Equal-value quantity exceeds the template limit")
            qty = raw.quantize(QUANTITY_STEP, rounding=ROUND_DOWN)
            cost = apply_costs(side="BUY", quantity=qty, price=price, model=self.costs, asset_class="crypto")
            if qty * price < 1 or -cost.cash_delta > self.allocation:
                raise APIError("invalid_strategy", "At initial opens each order must be worth at least "
                               "1 USDT and fit its equal share of the budget including costs")
            sizes[symbol] = qty
        return sizes

    def _execute(self, symbol: str, i: int) -> None:
        account = self.accounts[symbol]
        signal_ts, order = account.pending.pop(i)
        rows = self.series[symbol]
        bar = rows[i]
        # Current bar volume/high/low/close are unknowable at its open.
        cap = rows[i - 1].volume * self.fraction
        quantity = min(order.quantity, cap).quantize(QUANTITY_STEP, rounding=ROUND_DOWN)
        if order.side == "SELL":
            quantity = min(quantity, account.quantity)
        if quantity <= 0 or (order.side == "BUY" and order.quantity * bar.open < 1):
            self.rejected += 1
            return
        cost = apply_costs(side=order.side, quantity=quantity, price=bar.open,
                           model=self.costs, asset_class="crypto")
        if account.cash + cost.cash_delta < 0:
            self.rejected += 1
            return
        account.cash += cost.cash_delta
        # Cost basis and realized P&L include both commissions. Slippage is in the fill.
        realized = apply_average_fill(account, order.side, quantity, abs(cost.cash_delta) / quantity)
        accumulate(self.totals, cost)
        self.partial += int(quantity < order.quantity)
        if self.record:
            self.trades.append({
                "ts": bar.ts, "signal_ts": signal_ts, "symbol": symbol, "side": order.side,
                "quantity": float(quantity), "requested": float(order.quantity),
                "price": float(cost.effective_price), "fee": float(cost.commission),
                "slippage": float(cost.slippage_cost), "realized": float(realized),
            })

    def segment(self, params: dict, warmup: int, start: int, stop: int) -> list[Decimal]:
        """Trade [start, stop). Earlier history seeds indicators only."""
        equity = [ZERO] * (stop - start)
        for symbol, size in self.sizes(params).items():
            account = self.accounts[symbol]
            rows = self.series[symbol]
            evaluator = make_evaluator(self.template, {**params, "quantity": size})
            values = _recursive_indicator(self.template, params, rows[warmup:stop])
            lookback = params.get("slow", params.get("period", 1))
            # Cross detectors need the prior pair. No warm-up orders enter the account.
            for i in range(max(warmup, start - 1), stop):
                if i >= start and i in account.pending:
                    self._execute(symbol, i)
                ctx = _Context(rows[max(warmup, i - lookback + 1):i + 1], account, values[i - warmup])
                if self.template == "dca":
                    if DcaEvaluator.due(rows[i].ts // self.step + 1, params["interval_bars"]):
                        ctx.buy(size)
                else:
                    evaluator.on_bar(ctx)
                if i < start:
                    continue
                if ctx.signals and (self.template == "dca" or not account.pending):
                    account.pending[i + self.delay] = (rows[i].ts, ctx.signals[0])
                equity[i - start] += account.cash + account.quantity * rows[i].close
        return equity
