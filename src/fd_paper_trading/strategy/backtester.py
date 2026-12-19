"""Fill-at-close daily-bar backtester (design D5, spec: strategy-backtest).

Replays daily bars oldest-first through the shared ``on_bar(ctx)`` contract
against an in-memory portfolio. Fill rules:

- MARKET signals fill at the signal bar's close.
- LIMIT buys fill at the limit iff the bar's low is at or below it; LIMIT
  sells fill at the limit iff the bar's high is at or above it. Unfilled
  limits expire at bar end (no queue modeling — documented optimistic
  assumption).
- A buy whose cost exceeds available cash is skipped; the run continues.

The portfolio mirrors the live ledger semantics (signed position, average
cost, realized PnL per round trip) so backtest stats are comparable to live
paper behavior. Stats: ``total_return``, ``max_drawdown``, ``sharpe`` (daily
returns, √252-annualized), ``win_rate`` (per closed round trip), and
``trade_count`` (filled signals), plus one equity point per bar where
equity = cash + position marked at the bar's close.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from ..marketdata.provider import Bar
from .run_stats import headline_stats, max_drawdown as _max_drawdown, sharpe as _sharpe
from .costs import CostModel, CostTotals, accumulate, apply_costs
from .ctx import Signal, StrategyContext
from .risk_overlay import CooldownState, RiskConfig, evaluate_bar_overlay
from .spec import CodeSpec, StrategySpec, TemplateSpec
from .templates import make_evaluator
# The evaluator contract lives in a light module so the per-bar sandbox worker
# does not import this file (and its pydantic spec chain) on every spawn.
from .contracts import BarEvaluator, EvaluationError  # noqa: F401


class _TemplateBarEvaluator:
    def __init__(self, impl) -> None:
        self._impl = impl

    async def evaluate(self, ctx: StrategyContext) -> None:
        self._impl.on_bar(ctx)


def build_evaluator(spec: StrategySpec) -> BarEvaluator:
    """Build the per-run evaluator for a validated spec."""
    if isinstance(spec, TemplateSpec):
        return _TemplateBarEvaluator(make_evaluator(spec.template, spec.params))
    if isinstance(spec, CodeSpec):
        # Code-track strategies run in an isolated subprocess sandbox (D6).
        from .sandbox_worker import _SandboxBarEvaluator

        return _SandboxBarEvaluator(spec.source)
    raise EvaluationError(f"unsupported spec kind: {type(spec).__name__}")


# ---------------------------------------------------------------------------
# Portfolio (mirrors execution/service.py ledger semantics)
# ---------------------------------------------------------------------------


@dataclass
class _Portfolio:
    cash: Decimal
    position: Decimal = Decimal(0)
    avg_cost: Decimal | None = None
    realized_pnl: Decimal = Decimal(0)
    trade_count: int = 0
    closed_trips: int = 0
    winning_trips: int = 0
    #: Shares bought on the *current* bar (change paper-fees-and-t1-settlement).
    #: A daily bar is one trading day, so T+1 means these cannot be sold until the
    #: next bar. Reset at the start of each bar.
    bought_today: Decimal = Decimal(0)
    #: Settlement rule for this replay: "T+1" (equity) or "T+0" (crypto).
    settlement_rule: str = "T+1"
    _trip_realized: Decimal = field(default=Decimal(0))

    def apply(self, signed_qty: Decimal, price: Decimal) -> None:
        old = self.position
        new = old + signed_qty
        realized = Decimal(0)
        if old == 0 or (old > 0) == (signed_qty > 0):
            # Opening a trip, or adding in the trip's direction.
            if old == 0:
                self.avg_cost = price
                self._trip_realized = Decimal(0)
            else:
                self.avg_cost = (
                    abs(old) * self.avg_cost + abs(signed_qty) * price
                ) / abs(new)
        else:
            closing = min(abs(old), abs(signed_qty))
            direction = Decimal(1) if old > 0 else Decimal(-1)
            realized = closing * (price - self.avg_cost) * direction
            self._trip_realized += realized
            if new == 0 or (new > 0) != (old > 0):
                # Trip closed (flat or flipped); a flip opens a fresh trip.
                self.avg_cost = price if new != 0 else None
                self.closed_trips += 1
                if self._trip_realized > 0:
                    self.winning_trips += 1
                self._trip_realized = Decimal(0)
            # Partial close: avg_cost unchanged.
        self.position = new
        self.realized_pnl += realized

    def equity(self, mark: Decimal) -> Decimal:
        return self.cash + self.position * mark


def _fill_price(signal: Signal, bar: Bar) -> Decimal | None:
    if signal.limit_price is None:
        return bar.close
    if signal.side == "BUY":
        return signal.limit_price if bar.low <= signal.limit_price else None
    return signal.limit_price if bar.high >= signal.limit_price else None


def _apply_signal(
    portfolio: _Portfolio,
    signal: Signal,
    bar: Bar,
    costs: CostModel | None = None,
    totals: CostTotals | None = None,
    asset_class: str = "cn_equity",
) -> None:
    """Fill one signal against the bar, applying the cost model when enabled.

    Affordability is checked against the **cost-inclusive** cash requirement:
    a buy that fits at the raw price but not after slippage and commission must
    be skipped, otherwise the simulated cash could go negative — a state the
    live ledger cannot reach, which would make backtest and live incomparable.
    """
    price = _fill_price(signal, bar)
    if price is None:
        return  # limit not crossed — expires at bar end
    model = costs or CostModel()
    if signal.side == "SELL":
        # T+1 (change paper-fees-and-t1-settlement) restricts selling shares
        # bought on *this* bar. It only bites when there is a long position to
        # protect: the backtester deliberately allows opening a short from flat
        # (mirroring the live ledger's signed position), and T+1 has nothing to
        # say about that. So clamp only the same-day-bought portion of an
        # existing long, never a from-flat short.
        if portfolio.position > 0 and portfolio.settlement_rule == "T+1":
            sellable = portfolio.position - portfolio.bought_today
            qty = signal.quantity if signal.quantity <= sellable else sellable
            if qty <= 0:
                return  # nothing settled to sell — same-day round trip refused
        else:
            qty = signal.quantity
        fill = apply_costs(
            side="SELL", quantity=qty, price=price, model=model,
            asset_class=asset_class,
        )
    else:
        fill = apply_costs(
            side="BUY", quantity=signal.quantity, price=price, model=model,
            asset_class=asset_class,
        )
    if signal.side == "BUY":
        if fill.notional + fill.commission > portfolio.cash:
            return  # unaffordable buy skipped
        signed = signal.quantity
        portfolio.bought_today += signal.quantity
    else:
        signed = -qty
    portfolio.trade_count += 1
    portfolio.cash += fill.cash_delta
    # The position is carried at the effective fill price: cost is realized in the
    # average cost, so a later round trip measures PnL net of what was paid.
    portfolio.apply(signed, fill.effective_price)
    if totals is not None and model.enabled:
        accumulate(totals, fill)


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


def compute_stats(
    equity: list[Decimal], initial_cash: Decimal, portfolio: _Portfolio
) -> dict:
    """Backtest headline stats: the shared arithmetic plus this track's own fields.

    The pure arithmetic (return/drawdown/Sharpe/final) lives in
    ``run_stats.headline_stats`` so the live-paper track can produce the same
    numbers instead of growing a second implementation (design D2). What stays
    here is only what is the backtester's own: ``win_rate`` measured over closed
    round trips, which the paper ledger does not track.
    """
    stats = headline_stats(equity, initial_cash, portfolio.trade_count)
    win_rate = (
        portfolio.winning_trips / portfolio.closed_trips
        if portfolio.closed_trips
        else None
    )
    stats["win_rate"] = round(win_rate, 6) if win_rate is not None else None
    return stats


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


@dataclass
class BacktestResult:
    stats: dict
    equity_points: list[tuple[date, Decimal]]  # one per replayed bar
    #: Cost configuration snapshot + per-run totals. ``None`` on the zero-cost
    #: path so a run that never enabled costs records nothing new (the pre-v2
    #: record shape is preserved exactly, not merely equivalently).
    cost_config: dict | None = None
    cost_summary: dict | None = None
    #: Risk overlay provenance (spec: strategy-backtest "回测接受 run 级风控覆盖"):
    #: the config used and the bars it fired on, so a user comparing two runs —
    #: one with stops and one without — can attribute the difference. ``None``
    #: when no overlay was configured (record shape preserved exactly).
    risk_config: dict | None = None
    risk_triggers: list[dict] | None = None
    # Filled position, not raw strategy intentions. Use the delta to copy only
    # executions that actually passed the replay's inventory and cash checks.
    ending_position: Decimal = Decimal(0)
    last_bar_delta: Decimal = Decimal(0)


def _bar_date(bar: Bar) -> date:
    return datetime.fromtimestamp(bar.ts, tz=timezone.utc).date()


def _symbol_of(bars: list[Bar], ctx) -> str:
    """The symbol of the replayed series (single-symbol track: all bars share
    the instrument; the context does not carry the symbol itself)."""
    return getattr(bars[0], "symbol", "") if bars else ""


async def replay(
    bars: list[Bar],
    evaluator: BarEvaluator,
    initial_cash: Decimal,
    costs: CostModel | None = None,
    measure_from: int = 0,
    risk: RiskConfig | None = None,
    settlement_rule: str = "T+1",
    asset_class: str = "cn_equity",
) -> BacktestResult:
    """Replay bars through the evaluator; return stats + per-bar equity.

    ``costs`` defaults to a disabled model, which makes every call site that
    predates the cost model behave exactly as before (identity price, zero fees).

    ``risk`` defaults to no overlay, which makes every call site that predates
    the risk overlay behave exactly as before (bit-identical — spec "缺省零变化").

    ``measure_from`` is the index at which **measurement** begins. Bars before it
    are still replayed — the evaluator sees them and the portfolio trades them —
    but no equity point is recorded for them and stats start from the equity at
    that index. This exists for walk-forward, where the training window must be
    fed as history or an indicator-based strategy starts every test segment cold
    (a 30-bar SMA cannot fire inside a 40-bar window) and the whole exercise
    reports zero trades. Carrying the portfolio state across the boundary is the
    honest reading: the test segment starts with whatever the training segment
    left behind, rather than an artificial liquidation.
    """
    if not bars:
        raise EvaluationError("no bars to replay")
    if not 0 <= measure_from < len(bars):
        raise EvaluationError(
            f"measure_from={measure_from} is outside the bar range 0..{len(bars) - 1}"
        )
    model = costs or CostModel()
    totals = CostTotals()
    portfolio = _Portfolio(cash=initial_cash, settlement_rule=settlement_rule)
    curve: list[tuple[date, Decimal]] = []
    equity: list[Decimal] = []
    #: Equity at the measurement boundary — the baseline the measured returns are
    #: computed against, so a training period that gained 5% does not read as the
    #: test period having gained 5%.
    baseline: Decimal | None = None
    #: Risk overlay state (only used when ``risk`` is active).
    risk_cfg = risk if (risk is not None and risk.active) else None
    risk_triggers: list[dict] = []
    cooldown = CooldownState()
    peak_value: Decimal | None = None
    for i, bar in enumerate(bars):
        # New trading day: yesterday's buys have settled (T+1).
        portfolio.bought_today = Decimal(0)
        ctx = StrategyContext(
            bars[: i + 1], position=portfolio.position, cash=portfolio.cash
        )
        try:
            await evaluator.evaluate(ctx)
        except Exception as exc:
            raise EvaluationError(
                f"evaluation failed on bar {i} ({_bar_date(bar)}): {exc}"
            ) from exc

        # Risk overlay (after the strategy's own signals, before applying any of
        # them): a stop fire injects a close-out signal ahead of the strategy's
        # own instructions, so the overlay wins the bar. Cooldown suppression
        # drops re-entry signals for a cooling symbol (spec: 止损当根卖、策略
        # 原样买回在构造上不可能).
        if risk_cfg is not None:
            if portfolio.position > 0:
                trigger = evaluate_bar_overlay(
                    risk_cfg, _symbol_of(bars, ctx), "SELL",
                    entry_price=portfolio.avg_cost, peak_value=peak_value,
                    bar_open=bar.open, bar_close=bar.close,
                    bar_low=bar.low, bar_high=bar.high,
                )
            else:
                trigger = None
            if trigger is not None:
                risk_triggers.append({
                    "date": _bar_date(bar).isoformat(),
                    "symbol": trigger.symbol,
                    "kind": trigger.kind,
                    "trigger_level": str(trigger.trigger_level),
                    "fill_price": str(trigger.fill_price),
                    "detail": trigger.detail,
                })
                ctx.signals.insert(0, Signal(
                    side="SELL", quantity=abs(portfolio.position),
                ))
                cooldown.arm(trigger.symbol, risk_cfg.cooldown_bars)
            if portfolio.position > 0:
                mark = bar.close
                peak_value = mark if peak_value is None else max(peak_value, mark)
            cooldown.tick()

        position_before = portfolio.position
        for signal in ctx.signals:
            if cooldown.suppressed(_symbol_of(bars, ctx)) and signal.side == "BUY":
                continue  # cooldown: suppress re-entry for the cooling symbol
            _apply_signal(portfolio, signal, bar, model, totals, asset_class)
        eq = portfolio.equity(bar.close)
        if i < measure_from:
            continue
        if baseline is None:
            baseline = eq
        equity.append(eq)
        curve.append((_bar_date(bar), eq))
    if not equity:
        raise EvaluationError(
            f"no measured bars: measure_from={measure_from} leaves an empty window"
        )
    return BacktestResult(
        stats=compute_stats(equity, baseline if baseline is not None else initial_cash,
                            portfolio),
        equity_points=curve,
        cost_config=model.to_dict() if model.enabled else None,
        cost_summary=totals.to_dict() if model.enabled else None,
        risk_config=risk_cfg.to_dict() if risk_cfg is not None else None,
        risk_triggers=risk_triggers or None,
        ending_position=portfolio.position, last_bar_delta=portfolio.position - position_before,
    )
