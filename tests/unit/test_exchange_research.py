"""Deterministic, in-memory checks for the paper-exchange research engine."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from fd_paper_trading.api.errors import APIError
from fd_paper_trading.marketdata.provider import Bar
from fd_paper_trading.paper_exchange import research
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.strategy import indicators

START = datetime(2024, 1, 29, tzinfo=UTC)
BTC = "BTCUSDT"
ETH = "ETHUSDT"


def settings(days=6, **kwargs):
    return {
        "symbols": [BTC], "timeframe": "1d", "start": START.date().isoformat(),
        "end": (START.date() + timedelta(days=days - 1)).isoformat(),
        "template": "dca", "grid": {"interval_bars": [1], "quantity": [1]},
        "budget": "1000", "delay_bars": 1, "fee_bps": 0, "slippage_bps": 0,
        "participation_pct": 100, "train_bars": 0, "test_bars": 0,
        "objective": "return_pct", **kwargs,
    }


def bars(closes, *, volumes=None, opens=None, step=DAY):
    opens, volumes = opens or closes, volumes or [100] * len(closes)
    return [
        Bar(int(START.timestamp()) + step * i, Decimal(o), Decimal(max(o, c)),
            Decimal(min(o, c)), Decimal(c), Decimal(v))
        for i, (o, c, v) in enumerate(zip(opens, closes, volumes, strict=True))
    ]


def test_short_validation_steps_cannot_bypass_replay_limit():
    with pytest.raises(APIError, match="Overlapping"):
        research.validate(settings(100, timeframe="15m", train_bars=9576, test_bars=1))


def test_delay_uses_execution_open_and_previous_known_volume():
    rows = bars([100, 110, 150, 160], opens=[100, 105, 120, 150], volumes=[10, 2, 0, 5])
    result = research.run(settings(4, delay_bars=2, fee_bps=100, slippage_bps=100,
                                   participation_pct=25), {BTC: rows})
    assert result["trades"] == [{
        "symbol": BTC, "signal_ts": rows[0].ts, "ts": rows[2].ts, "side": "BUY",
        "price": 121.2, "quantity": 0.5, "requested": 1.0,
        "slippage": 0.6, "fee": 0.606, "realized": 0.0,
    }]
    assert result["stats"]["partial"] == result["stats"]["rejected"] == 1
    assert result["stats"]["final"] == pytest.approx(1000 - 60.6 - 0.606 + 80)
    assert result["curve"][1]["equity"] == 1000


def test_equal_notional_with_one_budget_no_cross_subsidy_or_forced_exit():
    result = research.run(settings(4, symbols=[BTC, ETH], budget="400"), {
        ETH: bars([10, 10, 10, 15]), BTC: bars([100, 100, 200, 200]),
    })
    assert result["quantities"] == {BTC: 1, ETH: 10}
    assert [(t["symbol"], t["quantity"]) for t in result["trades"]] == [(BTC, 1), (ETH, 10), (ETH, 10)]
    assert result["stats"]["final"] == 600
    assert result["stats"]["benchmark_pct"] == 75
    assert result["stats"]["excess_pct"] == -25
    assert result["stats"]["rejected"] == 3
    assert result["stats"]["win_rate_pct"] is None


def test_sell_realizes_both_sides_of_costs_and_monthly_returns_compound():
    result = research.run(settings(5, template="sma_cross", grid={"fast": [1], "slow": [2], "quantity": [1]},
                                   fee_bps=100), {BTC: bars([100, 90, 110, 100, 120])})
    buy, sell = result["trades"]
    assert (buy["side"], sell["side"]) == ("BUY", "SELL")
    assert buy["price"] == 100 and sell["price"] == 120
    assert sell["realized"] == 17.8
    assert result["stats"]["fees"] == 2.2
    assert result["stats"]["win_rate_pct"] == 100
    assert result["stats"]["profit_factor"] is None
    assert result["stats"]["final"] == 1017.8
    first, second = result["monthly"]
    assert first["month"] == "2024-01" and second["month"] == "2024-02"
    assert first["return_pct"] == 0
    assert second["drawdown_pct"] == pytest.approx(0.1)
    assert second["return_pct"] == pytest.approx(1.78)


def test_walk_forward_no_training_inventory_no_future_leakage_and_continuous_pending_orders():
    config = settings(9, train_bars=4, test_bars=2, grid={"interval_bars": [1], "quantity": [1, 2]})
    rows = bars([100, 110, 120, 130, 120, 80, 70, 80, 90])
    result = research.run(config, {BTC: rows})
    first, second, last = result["windows"]
    assert first["params"]["quantity"] == 2
    assert first["train_end"] < first["test_start"]
    assert first["test_end"] < second["test_start"]
    assert last["test_start"] == last["test_end"] == rows[-1].ts
    assert result["curve"][0] == {"ts": rows[4].ts, "equity": 1000, "benchmark": 1000, "drawdown_pct": 0}
    assert [t["ts"] for t in result["trades"]] == [b.ts for b in rows[5:]]
    assert [t["quantity"] for t in result["trades"][:3]] == [2, 2, 1]
    assert result["curve"][2]["equity"] == 980  # Prior position survived the change of parameters.
    assert result["params"] == result["ranking"][0]["params"] == last["params"]
    changed = research.run(config, {BTC: rows[:6] + bars([200] * 9)[6:]})
    assert changed["windows"][0] == first
    assert changed["windows"][1]["params"] == second["params"]
    assert changed["curve"][:2] == result["curve"][:2]


def test_intraday_optimization_min_drawdown_and_undefined_ratios():
    rows = bars([100, 100, 90, 80, 70, 60], step=14400)
    config = settings(1, timeframe="4h", objective="drawdown_pct",
                      grid={"interval_bars": [1], "quantity": [2, 1]})
    result = research.run(config, {BTC: rows})
    assert result["params"]["quantity"] == 1
    assert len(result["curve"]) == len(rows)
    assert result["stats"]["drawdown_pct"] == pytest.approx(10)
    assert result["stats"]["sharpe"] < 0
    assert result["stats"]["sortino"] < 0
    flat = research.run({**config, "objective": "sharpe"}, {BTC: bars([100] * 6, step=14400)})
    assert all(flat["stats"][k] is None for k in ("annualized_pct", "calmar", "sortino", "sharpe"))
    assert json.loads(json.dumps(flat, allow_nan=False)) == flat


@pytest.mark.parametrize(("template", "params"), [
    ("sma_cross", {"fast": 2, "slow": 5}),
    ("macd_cross", {"fast": 2, "slow": 5, "signal": 2}),
    ("rsi_reversion", {"period": 3, "oversold": 40, "overbought": 60}),
    ("bollinger_breakout", {"period": 3, "std_mult": 1}),
])
def test_template_replay_is_deterministic_and_causal(template, params):
    config = settings(45, template=template, grid={k: [v] for k, v in {**params, "quantity": 1}.items()})
    rows = bars([100, 95, 90, 88, 95, 100, 110, 115, 120] * 5)
    result = research.run(config, {BTC: rows})
    assert result["stats"]["trade_count"] > 1
    assert result["stats"]["annualized_pct"] is not None
    assert result == research.run(config, {BTC: rows})
    changed = research.run(config, {BTC: rows[:30] + bars([110] * 45)[30:]})
    assert result["curve"][:30] == changed["curve"][:30]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_linear_indicator_series_match_each_individual_history():
    values = [103, 99, 106, 111, 99, 95, 95, 98, 94, 112, 105, 97]
    assert indicators.rsi_series(values, 3) == [
        indicators.rsi(values[:i], 3) for i in range(1, len(values) + 1)
    ]
    assert indicators.macd_series(values, 2, 5, 3) == [
        indicators.macd(values[:i], 2, 5, 3) for i in range(1, len(values) + 1)
    ]


@pytest.mark.parametrize("changes", [
    {"symbols": [BTC, BTC]}, {"symbols": ["XAUUSD"]}, {"template": "custom", "source": "print()"},
    {"grid": {"interval_bars": [1]}}, {"grid": {"interval_bars": [1], "quantity": [1, 1]}},
    {"grid": {"interval_bars": [1], "quantity": [0.0000001]}},
    {"grid": {"interval_bars": [1], "quantity": [float("nan")]}},
    {"grid": {"interval_bars": [1], "quantity": list(range(1, 26))}},
    {"delay_bars": 0}, {"train_bars": 2}, {"train_bars": 2, "test_bars": 1, "days": 27},
    {"fee_bps": 101}, {"fee_bps": True}, {"slippage_bps": -1}, {"participation_pct": 0},
    {"start": "1999-12-30", "end": "2000-01-10"}, {"objective": "unknown"},
    {"timeframe": "15m", "days": 105}, {"days": 1097},
    {"days": 100, "timeframe": "15m", "grid": {"interval_bars": [1], "quantity": list(range(1, 7))}},
    {"template": "sma_cross", "grid": {"fast": [3], "slow": [2], "quantity": [1]}},
    {"template": "sma_cross", "grid": {"fast": [3], "slow": [5], "quantity": [1]}},
])
def test_rejects_invalid_requests_before_reading_history(changes):
    with pytest.raises(APIError) as exc:
        research.validate(settings(**changes))
    assert exc.value.code == "invalid_strategy"


def test_rejects_incomplete_history_and_out_of_budget_sizes():
    rows = bars([100] * 6)
    for bad in (rows[:-1], [rows[0], *rows[:-1]], list(reversed(rows))):
        with pytest.raises(APIError) as exc:
            research.run(settings(), {BTC: bad})
        assert exc.value.code == "feed_stale"
    with pytest.raises(APIError) as exc:
        research.run(settings(budget="100", fee_bps=1), {BTC: rows})
    assert exc.value.code == "invalid_strategy"


def test_snapshot_replay_uses_supplied_dates_not_host_clock_and_rounds_lot_down():
    config = settings(symbols=[BTC, ETH], start="2090-01-01", end="2090-01-06")
    origin = int(datetime(2090, 1, 1, tzinfo=UTC).timestamp())
    series = {
        symbol: [Bar(origin + i * DAY, *([Decimal(price)] * 4), Decimal("9e23")) for i in range(6)]
        for symbol, price in ((BTC, 100), (ETH, 30))
    }
    report = research.run(config, series)
    assert report["quantities"][ETH] == 3.333333
    assert report["trades"][1]["quantity"] == 3.333333
    assert report["monthly"][0]["month"] == "2090-01"


def companion(weight=40):
    return dict(weight_pct=weight, template="sma_cross", grid={"fast": [1], "slow": [2, 3], "quantity": [1]})


def test_portfolio_partitions_cash_and_volume_recomputes_curve_and_preserves_fill_identity():
    # Both templates issue a buy on the same bar. Sharing the full per-member
    # market cap would overfill, and sharing cash would subsidise one template.
    cfg = settings(6, fee_bps=10, slippage_bps=25)
    series = {BTC: bars([100, 90, 110, 100, 120, 110], volumes=[1] * 6)}
    combined = research.run(dict(cfg, companions=[companion()]), series)
    primary = research.run(dict(cfg, budget="600", participation_pct=60), series)
    partner = research.run(dict(cfg, budget="400", participation_pct=40, template="sma_cross",
                                grid=companion()["grid"]), series)
    assert [m["weight_pct"] for m in combined["members"]] == [60, 40]
    assert combined["stats"]["initial"] == 1000
    for i, single in enumerate((primary, partner)):
        member = combined["members"][i]
        assert Decimal(member["budget"]) == single["stats"]["initial"]
        assert member["stats"] == single["stats"]
        assert member["ranking"] == single["ranking"]
        assert [t for t in combined["trades"] if t["member"] == i] == [
            dict(trade, member=i) for trade in single["trades"]
        ]
    for field in ("fees", "slippage", "trade_count", "rejected", "partial", "final"):
        assert combined["stats"][field] == pytest.approx(primary["stats"][field] + partner["stats"][field])
    peak, max_drawdown, shared = 1000, 0, False
    for actual, a, b in zip(combined["curve"], primary["curve"], partner["curve"], strict=True):
        total = a["equity"] + b["equity"]
        assert actual["equity"] == pytest.approx(total)
        peak = max(peak, total)
        max_drawdown = max(max_drawdown, (1 - total / peak) * 100)
        fills = [t for t in combined["trades"] if t["ts"] == actual["ts"]]
        assert sum(t["quantity"] for t in fills) <= 1
        shared |= len(fills) == 2
    assert shared
    assert combined["stats"]["drawdown_pct"] == pytest.approx(max_drawdown)
    assert combined["members"][1]["validation"]["flags"] == ["in_sample", "selection_bias"]
    assert json.loads(json.dumps(combined, allow_nan=False)) == combined


def test_holdout_never_used_for_selection_and_inactive_samples_cannot_claim_zero_drift():
    cfg = settings(8, grid={"quantity": [1, 2], "interval_bars": [1]}, train_bars=4, test_bars=4)
    down = research.run(cfg, {BTC: bars([100, 110, 120, 130, 100, 95, 90, 80])})
    up = research.run(cfg, {BTC: bars([100, 110, 120, 130, 100, 110, 120, 130])})
    assert down["ranking"] == up["ranking"] and down["params"]["quantity"] == 2
    assert down["stats"]["final"] < 1000 < up["stats"]["final"]
    assert down["trades"][0]["signal_ts"] == down["windows"][0]["test_start"]
    window = down["windows"][0]
    assert window["train_trade_count"] == window["trade_count"] == 3
    risk = down["members"][0]["validation"]
    assert risk["mode"] == "holdout"
    assert risk["active_windows"] == 1
    assert risk["mean_gap_pp"] == pytest.approx((window["train_return_pct"] - window["return_pct"]) / 4)
    assert set(risk["flags"]) == {"few_windows", "selection_bias", "degradation"}
    inactive = research.run(cfg, {BTC: bars([100] * 8, volumes=[1] * 4 + [0] * 4)})
    risk = inactive["members"][0]["validation"]
    assert risk["active_windows"] == 0 and risk["mean_gap_pp"] is None
    assert "no_trades" in risk["flags"] and "degradation" not in risk["flags"]


def test_walk_forward_portfolio_clips_last_test_and_never_optimizes_on_a_later_sample():
    cfg = settings(12, train_bars=5, test_bars=3, grid={"quantity": [1, 2], "interval_bars": [1]},
                   companions=[companion()])
    prefix = [100, 110, 120, 130, 140, 100, 90, 80]
    old = research.run(cfg, {BTC: bars(prefix + [70, 60, 50, 40])})
    changed = research.run(cfg, {BTC: bars(prefix + [130, 150, 180, 210])})
    assert old["curve"][:3] == changed["curve"][:3]
    for a, b in zip(old["members"], changed["members"], strict=True):
        assert a["validation"]["mode"] == "rolling"
        assert [w["test_bars"] for w in a["windows"]] == [3, 3, 1]
        assert all(w["train_end"] < w["test_start"] and w["train_bars"] == 5 for w in a["windows"])
        assert a["windows"][0] == b["windows"][0]
        assert a["windows"][1]["params"] == b["windows"][1]["params"]
    assert old["members"][0]["validation"]["switches"] == 1
    assert "unstable" in old["members"][0]["validation"]["flags"]


@pytest.mark.parametrize("changes", [
    {"companions": [companion(10)] * 4},
    {"companions": [companion(50)] * 2},
    {"companions": [companion(False)]},
    {"companions": [companion(0.5)]},
    {"companions": [companion(0)]},
    {"companions": [dict(companion(), objective="sharpe")]},
    {"companions": [dict(companion(), template="custom")]},
    {"companions": [companion(10)], "budget": "99"},
    {"companions": [companion(95)], "budget": "100"},
    {"companions": [companion()], "grid": {"interval_bars": [1], "quantity": list(range(1, 24))}},
    {"companions": [companion()], "symbols": [BTC, ETH], "timeframe": "15m", "days": 100},
    {"companions": [companion()], "timeframe": "15m", "days": 100, "train_bars": 9000, "test_bars": 100},
])
def test_companion_cannot_bypass_budget_work_or_template_limits(changes):
    with pytest.raises(APIError) as exc:
        research.validate(settings(**changes))
    assert exc.value.code == "invalid_strategy"


def test_checkpoints_cover_all_members_and_pending_fills_but_not_one_bar_tails():
    cfg = settings(13, train_bars=6, test_bars=3, delay_bars=2, companions=[companion()])
    rows = bars([100, 90, 110, 95, 105, 100] * 2 + [98])
    result = research.run(cfg, {BTC: rows})
    audit = result["audit"]
    assert audit["windows"] == 6 and audit["prefixes"] == 4
    assert audit["fills"] == result["stats"]["trade_count"] > 0
    assert sum(m["contribution_pp"] for m in result["members"]) == pytest.approx(result["stats"]["return_pct"])
    assert all(t["ts"] - t["signal_ts"] == 2 * DAY for t in result["trades"])


@pytest.mark.parametrize("defect", ["window", "signal", "equity", "fill"])
def test_replay_rejects_future_dependent_results_and_invalid_timing(monkeypatch, defect):
    rows = bars([100, 90, 110, 95, 105, 100] * 2)
    config = settings(12, train_bars=5, test_bars=7)
    segment = research.Replay.segment

    def leaking(self, params, warmup, start, stop):
        equity = segment(self, params, warmup, start, stop)
        if self.record and len(self.series[BTC]) == len(rows):
            # Simulate an implementation that uses tomorrow's price at
            # yesterday's close. The shorter independent run must disagree.
            if defect == "equity":
                equity[0] += self.series[BTC][-1].close
            if defect == "fill":
                self.trades[0]["quantity"] += 1
            if defect == "signal":
                self.trades[-1]["signal_ts"] = self.trades[-1]["ts"]
        return equity

    monkeypatch.setattr(research.Replay, "segment", leaking)
    if defect == "window":
        monkeypatch.setattr(research, "splits", lambda *_: [(0, 4, 12)])
    with pytest.raises(APIError) as exc:
        research.run(config, {BTC: rows})
    assert exc.value.code == "research_lookahead"


def test_training_view_excludes_all_future_bars(monkeypatch):
    rows = bars([100] * 12)
    rank = research._rank
    cuts = []

    def observe(settings, series, member, warmup, stop):
        assert series[BTC] == rows[:stop]
        cuts.append(stop)
        return rank(settings, series, member, warmup, stop)

    monkeypatch.setattr(research, "_rank", observe)
    research.run(settings(12, train_bars=5, test_bars=3), {BTC: rows})
    assert cuts == [5, 8, 11]
