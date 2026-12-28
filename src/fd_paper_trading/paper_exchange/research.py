"""Bounded, deterministic grid search and bar-level walk-forward research."""

import math
from datetime import UTC, datetime
from decimal import Decimal
from itertools import groupby

import numpy as np

from ..errors import APIError
from ..marketdata.provider import Bar
from ..strategy.grid import sort_matrix
from .catalogue import DAY, TIMEFRAMES
from . import research_audit as audit
from .research_replay import Replay
from .research_validation import Member, diagnostics, plan, splits


def validate(settings: dict) -> None:
    """Reject malformed grids and excessive workloads before fetching any history."""
    plan(settings)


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


def _rank(settings: dict, series: dict, member: Member, start: int, stop: int) -> list[dict]:
    matrix = []
    # Never give the optimizer any validation bars, even to size an order.
    if any(len(rows) != stop for rows in series.values()):
        raise APIError("research_lookahead", "Optimizer received data outside the training range", 409)
    for params in member.candidates:
        trial = Replay(settings, series, record=False, weight_pct=member.weight_pct)
        equity = trial.segment(params, start, start, stop)
        stats = _stats(np.array([trial.initial, *equity], dtype=float), trial.step, trial.totals.fills)
        matrix.append({"params": params, "stats": stats})
    objective = settings["objective"]
    ranked = sort_matrix(matrix, objective, descending=objective != "drawdown_pct")
    return [{"params": row["params"], **row["stats"]} for row in ranked]


def _performance(runs: list[Replay], values: np.ndarray, benchmark_pct: float) -> dict:
    step = runs[0].step
    stats = _stats(values, step, sum(r.totals.fills for r in runs))
    returns = np.diff(values) / values[:-1]
    downside = np.sqrt(np.mean(np.minimum(returns, 0) ** 2))
    periods = 365 * DAY / step
    years = len(returns) / periods
    annual = None
    if years >= 30 / 365:
        with np.errstate(over="ignore"):
            annual = float(np.expm1(np.log(values[-1] / values[0]) / years) * 100)
    realized = [trade["realized"] for r in runs for trade in r.trades if trade["side"] == "SELL"]
    wins = [result for result in realized if result > 0]
    losses = -sum(result for result in realized if result < 0)
    stats.update(
        initial=float(values[0]), final=float(values[-1]), annualized_pct=annual,
        calmar=annual / stats["drawdown_pct"] if annual is not None and stats["drawdown_pct"] else None,
        sortino=float(np.mean(returns) * math.sqrt(periods) / downside) if downside else None,
        profit_factor=sum(wins) / losses if losses else None,
        win_rate_pct=100 * len(wins) / len(realized) if realized else None,
        benchmark_pct=benchmark_pct, excess_pct=stats["return_pct"] - benchmark_pct,
        fees=float(sum(r.totals.commission for r in runs)),
        slippage=float(sum(r.totals.slippage for r in runs)),
        partial=sum(r.partial for r in runs), rejected=sum(r.rejected for r in runs),
    )
    return {key: value if value is None or math.isfinite(value) else None for key, value in stats.items()}


def _report(runs: list[Replay], times: list[int], values: np.ndarray, benchmark: np.ndarray) -> dict:
    stats = _performance(runs, values, _return(benchmark[0], benchmark[-1]))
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
    trades = [trade if len(runs) == 1 else dict(trade, member=i)
              for i, replay in enumerate(runs) for trade in replay.trades]
    return {"stats": stats, "curve": curve, "monthly": monthly,
            "trades": sorted(trades, key=lambda trade: trade["ts"])}


def _evaluate(settings, member, series, times, periods):
    settings = dict(settings, template=member.template)
    replay = Replay(settings, series, record=True, weight_pct=member.weight_pct)
    windows, values = [], [replay.initial]
    for warmup, start, stop in periods:
        cutoff = start or stop
        training = {symbol: series[symbol][:cutoff] for symbol in settings["symbols"]}
        ranking = _rank(settings, training, member, warmup, cutoff)
        best = ranking[0]
        fills = replay.totals.fills
        equity = audit.checked_segment(replay, best["params"], warmup, start, stop)
        if start:
            stats = _stats(np.array([values[-1], *equity], dtype=float), replay.step, replay.totals.fills - fills)
            windows.append({
                "train_start": times[warmup], "train_end": times[start - 1],
                "test_start": times[start], "test_end": times[stop - 1],
                "params": best["params"], "train_return_pct": best["return_pct"],
                "return_pct": stats["return_pct"], "drawdown_pct": stats["drawdown_pct"],
                "train_bars": start - warmup, "test_bars": stop - start,
                "train_trade_count": best["trade_count"], "trade_count": stats["trade_count"],
                "train_daily_pct": best["return_pct"] * DAY / ((start - warmup) * replay.step),
                "test_daily_pct": stats["return_pct"] * DAY / ((stop - start) * replay.step),
            })
        values.extend(equity)
    details = {
        "template": member.template, "weight_pct": member.weight_pct, "budget": format(replay.initial, "f"),
        "params": best["params"], "ranking": ranking, "windows": windows,
        "quantities": {symbol: float(size) for symbol, size in replay.sizes(best["params"]).items()},
        "validation": diagnostics(windows, len(member.candidates)),
    }
    return replay, values, details


def run(settings: dict, series: dict[str, list[Bar]]) -> dict:
    """Run off the event loop against one complete, aligned snapshot of closed bars."""
    origin, count, members = plan(settings)
    step = TIMEFRAMES[settings["timeframe"]]
    times = [origin + i * step for i in range(count)]
    for symbol in settings["symbols"]:
        bars = series.get(symbol, [])
        if (len(bars) != count or any(bar.ts != ts or not bar.volume.is_finite() or bar.volume < 0
                or not all(price.is_finite() and price > 0 for price in (bar.open, bar.close))
                for ts, bar in zip(times, bars))):
            raise APIError("feed_stale", "Research requires complete, aligned candles", 409)

    train = settings["train_bars"]
    periods = splits(count, train, settings["test_bars"])
    audit.check_windows(periods, count, train, settings["test_bars"])
    initial = Decimal(settings["budget"])
    allocation = initial / len(settings["symbols"])
    # All members have identical symbol weights, calendar and evaluation dates.
    benchmark = np.array([initial] + [
        sum(allocation * series[s][i].close / series[s][train].open for s in settings["symbols"])
        for i in range(train, count)
    ], dtype=float)
    runs, curves, reports = [], [], []
    for member in members:
        replay, equity, details = _evaluate(settings, member, series, times, periods)
        runs.append(replay)
        curves.append(equity)
        reports.append(details)
    # Compute drawdown and ratios from combined equity, never by averaging member ratios.
    combined = np.array([sum(row) for row in zip(*curves, strict=True)], dtype=float)
    result = _report(runs, times[train:], combined, benchmark)
    for replay, equity, details in zip(runs, curves, reports, strict=True):
        details["stats"] = (result["stats"] if len(members) == 1
                            else _performance([replay], np.array(equity, dtype=float), result["stats"]["benchmark_pct"]))
        details["contribution_pp"] = float((equity[-1] - equity[0]) * 100 / initial)
    audit.check_fills(result["trades"], times[train:], step, settings["delay_bars"])
    checks = dict(protocol=audit.PROTOCOL, fills=len(result["trades"]),
                  windows=len(members) * len(periods) if train else 0,
                  prefixes=len(members) * sum(stop - start > 1 for _, start, stop in periods))
    # The original report format exposes the primary template at top level.
    return {**result, "engine": audit.ENGINE, "members": reports, "audit": checks,
            **{key: reports[0][key] for key in ("params", "ranking", "windows", "quantities")}}
