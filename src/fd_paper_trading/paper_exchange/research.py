"""Bounded, deterministic grid search and bar-level walk-forward research."""

import math
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from itertools import groupby

import numpy as np

from ..api.errors import APIError
from ..marketdata.provider import Bar
from ..strategy.walk_forward import expand_grid, grid_size, sort_matrix
from . import strategies
from .catalogue import DAY, TIMEFRAMES
from .research_replay import Replay

MAX_WINDOWS = 24
MAX_BARS = 10_000
MAX_WORK = 50_000
MAX_TRAIN_WORK = 100_000


def _required(template: str, params: dict) -> int:
    """Number of closes before the first possible decision, including its bar."""
    if template == "dca":
        return params["interval_bars"]
    if template in ("macd_cross", "sma_cross"):
        return params["slow"] + params.get("signal", 1)
    return params["period"] + int(template == "rsi_reversion")


def _configuration(settings: dict) -> tuple[int, int, list[dict]]:
    symbols = settings["symbols"]
    timeframe = settings["timeframe"]
    if (not 1 <= len(symbols) <= 4 or len(set(symbols)) != len(symbols)
            or not set(symbols).issubset(strategies.SYMBOLS)
            or timeframe not in ("15m", "1h", "4h", "1d")):
        raise APIError("invalid_strategy", "Use 1–4 distinct crypto pairs and a supported interval")
    start = date.fromisoformat(settings["start"])
    end = date.fromisoformat(settings["end"])
    days = (end - start).days + 1
    count = days * DAY // TIMEFRAMES[timeframe]
    # The API verifies completion against its venue clock. Replays use only supplied data.
    if not 1 <= days <= 1096 or start < date(2000, 1, 1) or count > MAX_BARS:
        raise APIError("invalid_strategy", "Choose at most 1096 UTC days since 2000 and 10000 bars per pair")
    template, grid = settings["template"], settings["grid"]
    if (template not in strategies.PARAM_LIMITS or not isinstance(grid, dict)
            or set(grid) != set(strategies.PARAM_LIMITS[template])
            or not 1 <= grid_size(grid) <= strategies.SCAN_LIMIT
            or any(not isinstance(values, list) or len(set(values)) != len(values)
                   or not all(type(v) in (int, float) and math.isfinite(v) for v in values)
                   for values in grid.values())):
        raise APIError("invalid_strategy", "Supply all template parameters with 1–24 unique combinations")
    if count * len(symbols) * grid_size(grid) > MAX_WORK:
        raise APIError("invalid_strategy", "Bars × pairs × combinations exceeds 50000")
    if settings["objective"] not in ("return_pct", "drawdown_pct", "sharpe"):
        raise APIError("invalid_strategy", "Unknown ranking objective")
    train, test, delay = settings["train_bars"], settings["test_bars"], settings["delay_bars"]
    if (any(type(v) is not int or not 0 <= v <= MAX_BARS for v in (train, test, delay))
            or not 1 <= delay <= 10 or bool(train) != bool(test) or count - train <= delay
            or (test and count - train > MAX_WINDOWS * test)):
        raise APIError("invalid_strategy", "Choose a valid delay and either 0/0 or at most 24 test windows")
    # Every overlapping training window starts from cash and replays its own history.
    if test and train * math.ceil((count - train) / test) * len(symbols) * grid_size(grid) > MAX_TRAIN_WORK:
        raise APIError("invalid_strategy", "Overlapping training windows exceed the replay limit")
    budget = Decimal(str(settings["budget"]))
    if (not budget.is_finite() or budget < 10 or not math.isfinite(float(budget))
            or any(type(settings[key]) not in (int, float)
                   for key in ("fee_bps", "slippage_bps", "participation_pct"))
            or not 0 <= settings["fee_bps"] <= 100 or not 0 <= settings["slippage_bps"] <= 500
            or not 0.01 <= settings["participation_pct"] <= 100):
        raise APIError("invalid_strategy", "Check budget, fees, slippage and volume participation")
    candidates = []
    # Stable ordering for ties, even when settings pass through JSONB.
    for params in expand_grid(dict(sorted(grid.items()))):
        spec = strategies.validate({"symbol": symbols[0], "template": template, "params": params,
                                    "budget": budget})
        if _required(template, spec.params) + delay > (train or count):
            raise APIError("invalid_strategy", "The training range is too short for the template and delay")
        candidates.append(spec.params)
    return (start - date(1970, 1, 1)).days * DAY, count, candidates


def _plan(settings: dict) -> tuple[int, int, list[dict]]:
    try:
        return _configuration(settings)
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        raise APIError("invalid_strategy", "Check the research settings") from None


def validate(settings: dict) -> None:
    """Reject malformed grids and excessive workloads before fetching any history."""
    _plan(settings)


def _return(first: float, last: float) -> float:
    return float((last / first - 1) * 100)


def _drawdowns(values: np.ndarray) -> np.ndarray:
    return (1 - values / np.maximum.accumulate(values)) * 100


def _stats(values: np.ndarray, step: int, trade_count: int) -> dict:
    returns = np.diff(values) / values[:-1]
    deviation = np.std(returns, ddof=1) if len(returns) > 1 else 0
    sharpe = float(np.mean(returns) * math.sqrt(365 * DAY / step) / deviation) if deviation else None
    return {"return_pct": _return(values[0], values[-1]), "drawdown_pct": float(_drawdowns(values).max()),
            "sharpe": sharpe, "trade_count": trade_count}


def _rank(settings: dict, series: dict, candidates: list[dict], start: int, stop: int) -> list[dict]:
    matrix = []
    for params in candidates:
        trial = Replay(settings, series, record=False)
        equity = trial.segment(params, start, start, stop)
        stats = _stats(np.array([trial.initial, *equity], dtype=float), trial.step, trial.totals.fills)
        matrix.append({"params": params, "stats": stats})
    objective = settings["objective"]
    ranked = sort_matrix(matrix, objective, descending=objective != "drawdown_pct")
    return [{"params": row["params"], **row["stats"]} for row in ranked]


def _report(replay: Replay, times: list[int], values: np.ndarray, benchmark: np.ndarray) -> dict:
    stats = _stats(values, replay.step, replay.totals.fills)
    returns = np.diff(values) / values[:-1]
    downside = np.sqrt(np.mean(np.minimum(returns, 0) ** 2))
    periods = 365 * DAY / replay.step
    years = len(returns) / periods
    annual = None
    if years >= 30 / 365:
        with np.errstate(over="ignore"):
            annual = float(np.expm1(np.log(values[-1] / values[0]) / years) * 100)
    realized = [trade["realized"] for trade in replay.trades if trade["side"] == "SELL"]
    wins = [result for result in realized if result > 0]
    losses = -sum(result for result in realized if result < 0)
    benchmark_pct = _return(benchmark[0], benchmark[-1])
    stats.update(
        initial=float(values[0]), final=float(values[-1]), annualized_pct=annual,
        calmar=annual / stats["drawdown_pct"] if annual is not None and stats["drawdown_pct"] else None,
        sortino=float(np.mean(returns) * math.sqrt(periods) / downside) if downside else None,
        profit_factor=sum(wins) / losses if losses else None,
        win_rate_pct=100 * len(wins) / len(realized) if realized else None,
        benchmark_pct=benchmark_pct, excess_pct=stats["return_pct"] - benchmark_pct,
        fees=float(replay.totals.commission), slippage=float(replay.totals.slippage),
        partial=replay.partial, rejected=replay.rejected,
    )
    stats = {key: value if value is None or math.isfinite(value) else None for key, value in stats.items()}
    drawdown = _drawdowns(values)
    curve = [{"ts": ts, "equity": float(values[i]), "benchmark": float(benchmark[i]),
              "drawdown_pct": float(drawdown[i])} for i, ts in enumerate(times, 1)]
    monthly = []
    months = (datetime.fromtimestamp(ts, UTC).strftime("%Y-%m") for ts in times)
    start = 0
    for month, group in groupby(months):
        end = start + sum(1 for _ in group)
        monthly.append({"month": month, "return_pct": _return(values[start], values[end]),
                        "benchmark_pct": _return(benchmark[start], benchmark[end]),
                        "drawdown_pct": float(_drawdowns(values[start:end + 1]).max())})
        start = end
    return {"stats": stats, "curve": curve, "monthly": monthly,
            "trades": sorted(replay.trades, key=lambda trade: trade["ts"])}


def run(settings: dict, series: dict[str, list[Bar]]) -> dict:
    """Run off the event loop against one complete, aligned snapshot of closed bars."""
    origin, count, candidates = _plan(settings)
    replay = Replay(settings, series, record=True)
    times = [origin + i * replay.step for i in range(count)]
    for symbol in settings["symbols"]:
        bars = series.get(symbol, [])
        if (len(bars) != count or any(bar.ts != ts or not bar.volume.is_finite() or bar.volume < 0
                or not all(price.is_finite() and price > 0 for price in (bar.open, bar.close))
                for ts, bar in zip(times, bars))):
            raise APIError("feed_stale", "Research requires complete, aligned candles", 409)

    train, test = settings["train_bars"], settings["test_bars"]
    windows, values = [], [replay.initial]
    for start in range(train, count, test or count):
        stop = min(count, start + (test or count))
        ranking = _rank(settings, series, candidates, start - train, start if train else count)
        best = ranking[0]
        equity = replay.segment(best["params"], start - train, start, stop)
        if train:
            stats = _stats(np.array([values[-1], *equity], dtype=float), replay.step, 0)
            windows.append({
                "train_start": times[start - train], "train_end": times[start - 1],
                "test_start": times[start], "test_end": times[stop - 1],
                "params": best["params"], "train_return_pct": best["return_pct"],
                "return_pct": stats["return_pct"], "drawdown_pct": stats["drawdown_pct"],
            })
        values.extend(equity)

    # Equal-weight buy and hold from the first evaluated open, also for OOS.
    benchmark = [replay.initial] + [
        sum(replay.allocation * series[s][i].close / series[s][train].open for s in replay.accounts)
        for i in range(train, count)
    ]
    return {
        **_report(replay, times[train:], np.array(values, dtype=float), np.array(benchmark, dtype=float)),
        "params": best["params"], "ranking": ranking, "windows": windows,
        "quantities": {symbol: float(size) for symbol, size in replay.sizes(best["params"]).items()},
    }
