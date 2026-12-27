"""Bounded research plans, chronological splits and out-of-sample diagnostics."""

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from statistics import fmean

from ..errors import APIError
from ..strategy.grid import expand_grid, grid_size
from . import strategy_parameters as strategies
from .catalogue import DAY, TIMEFRAMES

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


@dataclass(frozen=True)
class Member:
    template: str
    weight_pct: int
    candidates: list[dict]


def _member(item: dict, weight: int, symbol: str, budget: Decimal, bars: int, delay: int) -> Member:
    template, grid = item["template"], item["grid"]
    if (template not in strategies.PARAM_LIMITS or not isinstance(grid, dict)
            or set(grid) != set(strategies.PARAM_LIMITS[template])
            or not 1 <= grid_size(grid) <= strategies.SCAN_LIMIT
            or any(not isinstance(values, list) or len(set(values)) != len(values)
                   or not all(type(v) in (int, float) and math.isfinite(v) for v in values)
                   for values in grid.values())):
        raise APIError("invalid_strategy", "Supply all template parameters with 1–24 unique combinations")
    candidates = []
    # Stable ordering for ties, even when settings pass through JSONB.
    for params in expand_grid(dict(sorted(grid.items()))):
        spec = strategies.validate({"symbol": symbol, "template": template, "params": params,
                                    "budget": budget * weight / 100})
        if _required(template, spec.params) + delay > bars:
            raise APIError("invalid_strategy", "The training range is too short for the template and delay")
        candidates.append(spec.params)
    return Member(template, weight, candidates)


def _configuration(settings: dict) -> tuple[int, int, list[Member]]:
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
    if settings["objective"] not in ("return_pct", "drawdown_pct", "sharpe"):
        raise APIError("invalid_strategy", "Unknown ranking objective")
    train, test, delay = settings["train_bars"], settings["test_bars"], settings["delay_bars"]
    if (any(type(v) is not int or not 0 <= v <= MAX_BARS for v in (train, test, delay))
            or not 1 <= delay <= 10 or bool(train) != bool(test) or count - train <= delay
            or (test and count - train > MAX_WINDOWS * test)):
        raise APIError("invalid_strategy", "Choose a valid delay and either 0/0 or at most 24 test windows")
    budget = Decimal(str(settings["budget"]))
    if (not budget.is_finite() or budget < 10 or not math.isfinite(float(budget))
            or any(type(settings[key]) not in (int, float)
                   for key in ("fee_bps", "slippage_bps", "participation_pct"))
            or not 0 <= settings["fee_bps"] <= 100 or not 0 <= settings["slippage_bps"] <= 500
            or not 0.01 <= settings["participation_pct"] <= 100):
        raise APIError("invalid_strategy", "Check budget, fees, slippage and volume participation")
    extra = settings.get("companions", [])
    if (not isinstance(extra, list) or len(extra) > 3 or any(
            not isinstance(row, dict) or set(row) != {"template", "grid", "weight_pct"}
            or type(row["weight_pct"]) is not int or not 1 <= row["weight_pct"] <= 99 for row in extra)):
        raise APIError("invalid_strategy", "Use up to three additional members with integer percentage weights")
    primary = 100 - sum(row["weight_pct"] for row in extra)
    if primary < 1:
        raise APIError("invalid_strategy", "Leave at least one percent of the portfolio for the first member")
    members = [_member(settings, primary, symbols[0], budget, train or count, delay)]
    members.extend(_member(row, row["weight_pct"], symbols[0], budget, train or count, delay) for row in extra)
    total = sum(len(member.candidates) for member in members)
    if total > strategies.SCAN_LIMIT or count * len(symbols) * total > MAX_WORK:
        raise APIError("invalid_strategy", "Allow up to 24 candidates and 50000 bars × pairs × candidates in total")
    if test and train * math.ceil((count - train) / test) * len(symbols) * total > MAX_TRAIN_WORK:
        raise APIError("invalid_strategy", "Overlapping training windows exceed the replay limit")
    return (start - date(1970, 1, 1)).days * DAY, count, members


def plan(settings: dict) -> tuple[int, int, list[Member]]:
    try:
        return _configuration(settings)
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        raise APIError("invalid_strategy", "Check the research settings") from None


def splits(count: int, train: int, test: int) -> list[tuple[int, int, int]]:
    """Training start, evaluation start, exclusive end. Never shuffle bars."""
    if not train or count - train <= test:
        return [(0, train, count)]
    # Import sklearn in the process-pool worker, never on the request path.
    from sklearn.model_selection import TimeSeriesSplit

    n = math.ceil((count - train) / test)
    split = TimeSeriesSplit(n_splits=n, max_train_size=train, test_size=test)
    # A short last window is valid. Pad *indices* so sklearn anchors the
    # initial training window at zero, then truncate before accessing data.
    axis = range(train + n * test)
    return [(int(a[0]), int(b[0]), min(count, int(b[-1]) + 1)) for a, b in split.split(axis)]


def diagnostics(windows: list[dict], candidates: int) -> dict:
    """Descriptive warning signs only. An inactive pair is not evidence of zero drift."""
    active = [w for w in windows if w["trade_count"] and w["train_trade_count"]]
    gap = fmean(w["train_daily_pct"] - w["test_daily_pct"] for w in active) if active else None
    switches = sum(a["params"] != b["params"] for a, b in pairwise(windows))
    flags = []
    if not windows:
        flags.append("in_sample")
    elif len(active) < 3:
        flags.append("few_windows")
    if windows and not active:
        flags.append("no_trades")
    if candidates > 1:
        flags.append("selection_bias")
    if gap is not None and gap > 0 and fmean(w["train_daily_pct"] for w in active) > 0:
        flags.append("degradation")
    if switches and switches * 2 >= len(windows) - 1:
        flags.append("unstable")
    mode = "in_sample" if not windows else "holdout" if len(windows) == 1 else "rolling"
    return dict(mode=mode, candidates=candidates, windows=len(windows), active_windows=len(active),
                switches=switches, mean_gap_pp=gap, flags=flags)
