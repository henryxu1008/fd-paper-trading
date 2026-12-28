"""Checks for the local bar replay. Keep computation free of storage or HTTP dependencies."""

import hashlib
from copy import copy, deepcopy

import orjson

from ..errors import APIError
from .research_replay import Replay

ENGINE = "6.2"
PROTOCOL = "8.1"


def fingerprint(value) -> str:
    return hashlib.sha256(orjson.dumps(value, option=orjson.OPT_SORT_KEYS)).hexdigest()


def experiment(settings, source, dataset) -> str:
    # Request IDs, the replay lineage and the lock itself never alter an experiment.
    plan = {k: v for k, v in settings.items() if k not in ("replay_of", "experiment_lock")}
    return fingerprint(dict(engine=ENGINE, protocol=PROTOCOL, source=source, dataset=dataset, settings=plan))


def _reject() -> None:
    raise APIError("research_lookahead", "The replay failed chronological validation", 409)


def check_windows(periods, count, train, test):
    # Validate the split output independently of the splitter, before fitting.
    cursor = train
    for warmup, start, stop in periods:
        if (start != cursor or warmup != start - train or stop <= start
                or stop != min(count, start + (test or count))):
            _reject()
        cursor = stop
    if cursor != count:
        _reject()


def checked_segment(replay: Replay, params, warmup, start, stop):
    """Replay the first half twice with and without the later bars.

    Carry cash, holdings and unfilled signals from previous windows, but
    never duplicate earlier candles, trades or previous windows' work.
    A one-bar tail has no shorter nonempty prefix to compare.
    """
    cut = (start + stop) // 2
    before = len(replay.trades)
    if cut > start:
        probe = copy(replay)
        probe.accounts = deepcopy(replay.accounts)
        probe.totals = copy(replay.totals)
        probe.trades = []
        probe.series = {symbol: rows[:cut] for symbol, rows in replay.series.items()}
        prefix = probe.segment(params, warmup, start, cut)
    equity = replay.segment(params, warmup, start, stop)
    if cut > start:
        boundary = next(iter(replay.series.values()))[cut].ts
        trades = [row for row in replay.trades[before:] if row["ts"] < boundary]
        if equity[:cut - start] != prefix or trades != probe.trades:
            _reject()
    return equity


def check_fills(trades, times, step, delay):
    first, last = times[0], times[-1]
    for trade in trades:
        signal, fill = trade["signal_ts"], trade["ts"]
        if not (first <= signal < fill <= last and (signal - first) % step == 0
                and fill == signal + step * delay):
            _reject()
