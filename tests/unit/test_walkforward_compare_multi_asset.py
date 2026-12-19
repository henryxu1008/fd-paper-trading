"""Walk-forward and run comparison accept crypto/US runs (task 6.3)."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backtest_bars import daily_bars
from fd_paper_trading.strategy import replay, validate_spec
from fd_paper_trading.strategy.run_comparison import compare_runs
from fd_paper_trading.strategy.walk_forward import run_walk_forward


class _SameBarRoundTrip:
    """Buy then sell on the first bar: only T+0 may let the sell through."""

    def __init__(self):
        self._done = False

    async def evaluate(self, ctx):
        if not self._done:
            self._done = True
            ctx.buy(Decimal("0.5"))
            ctx.sell(Decimal("0.5"))


async def _replay_trade_count(settlement_rule: str) -> int:
    result = await replay(
        daily_bars([100, 101, 102, 103], volume=0), _SameBarRoundTrip(), Decimal("1000"),
        settlement_rule=settlement_rule,
    )
    return result.stats["trade_count"]


@pytest.mark.asyncio
async def test_crypto_same_day_round_trip_needs_t0():
    assert await _replay_trade_count("T+0") == 2
    assert await _replay_trade_count("T+1") == 1


@pytest.mark.asyncio
async def test_walk_forward_carries_settlement_rule_for_crypto():
    spec = validate_spec({
        "kind": "template", "template": "dca", "symbol": "BTC-USD",
        "params": {"quantity": 0.01, "interval_bars": 1},
    })
    out = await run_walk_forward(
        spec, daily_bars(range(100, 140), volume=0), Decimal("10000"),
        train_window=10, test_window=10, step=10, settlement_rule="T+0",
    )
    assert out.windows, "walk-forward produced no windows"
    assert all(w.stats for w in out.windows)


def _run(params):
    return SimpleNamespace(
        id=uuid4(), strategy_id="s1", strategy_version=1, mode="BACKTEST",
        status="COMPLETED", params=params,
    )


def test_comparison_accepts_two_crypto_runs():
    profile = {"settlement": "T+0", "lot": 0.00000001,
               "price_world": "fd-open-data-mcp", "cost": None}
    params = {
        "start": "2026-01-01", "end": "2026-01-20", "initial_cash": "10000",
        "simulation_profile": profile,
    }
    window = (date(2026, 1, 1), date(2026, 1, 20))
    stats = {"total_return": 0.1, "trade_count": 4}
    out = compare_runs(
        run=_run(params), other=_run(params),
        run_window_=window, other_window=window,
        run_stats=stats, other_stats=stats,
    )
    assert out["comparable"] is True
    assert out["reasons"] == []


def test_comparison_refuses_mixed_settlement():
    base = {
        "start": "2026-01-01", "end": "2026-01-20", "initial_cash": "10000",
    }
    t0 = {**base, "simulation_profile": {
        "settlement": "T+0", "lot": 0.00000001, "price_world": "x", "cost": None}}
    t1 = {**base, "simulation_profile": {
        "settlement": "T+1", "lot": 1, "price_world": "x", "cost": None}}
    window = (date(2026, 1, 1), date(2026, 1, 20))
    stats = {"total_return": 0.1}
    out = compare_runs(
        run=_run(t0), other=_run(t1),
        run_window_=window, other_window=window,
        run_stats=stats, other_stats=stats,
    )
    assert out["comparable"] is False
    assert any(r["dimension"] == "simulation_profile.settlement" for r in out["reasons"])
