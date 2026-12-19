from datetime import UTC, datetime
from decimal import Decimal

from fd_paper_trading.paper_markets.domain import (
    BTC, XAU, Tick, aggregate_bars, gold_is_open, gold_last_minute,
    lookback_start, quote_state,
)


def _ts(day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 12, day, hour, minute, tzinfo=UTC).timestamp())


def test_quotes_fail_closed_over_time_and_on_clock_skew():
    assert quote_state(None, 1200) == "unavailable"
    assert quote_state(1201, 1200) == "unavailable"
    assert quote_state(900, 1200) == "fresh"
    assert quote_state(899, 1200) == "stale"
    assert quote_state(1200, 1200) == "fresh"


def test_declared_gold_calendar_and_latest_completed_active_minute():
    # 18 Dec 2026 is Friday; the holiday calendar is intentionally not modeled.
    assert gold_is_open(_ts(18, 20, 59))
    assert not gold_is_open(_ts(18, 21))
    assert not gold_is_open(_ts(19, 12))
    assert gold_is_open(_ts(21, 0))
    assert gold_last_minute(_ts(19, 12)) == _ts(18, 20, 59)


def test_btc_uses_one_minute_history_for_all_intervals_and_retains_wicks():
    start = _ts(19, 12)  # Saturday is not a closure for BTC.
    ticks = (
        Tick(start + 1, 5_000_000, "RESET"),
        Tick(start + 123, 6_200_000, "UP"),
        Tick(start + 134, 3_800_000, "DOWN"),
    )
    minutes = aggregate_bars(BTC, "1m", 5, start, start + 299, ticks)
    merged = aggregate_bars(BTC, "5m", 1, start, start + 299, ticks)[0]
    assert merged["open"] == minutes[0]["open"]
    assert merged["close"] == minutes[-1]["close"] == "38000.00"
    assert Decimal(merged["high"]) == max(Decimal(item["high"]) for item in minutes) == 62000
    assert Decimal(merged["low"]) == min(Decimal(item["low"]) for item in minutes) == 38000
    assert Decimal(merged["volume"]) == sum(Decimal(item["volume"]) for item in minutes) == 0


def test_gold_has_no_fabricated_weekend_candles_and_same_aggregate_close():
    latest = gold_last_minute(_ts(19, 12))
    minutes = aggregate_bars(XAU, "1m", 5, lookback_start(XAU, "1m", 5, latest), latest)
    five = aggregate_bars(XAU, "5m", 1, lookback_start(XAU, "5m", 1, latest), latest)[0]
    assert minutes[-1]["ts"] == _ts(18, 20, 59)
    assert five["ts"] == _ts(18, 20, 55) and five["close"] == minutes[-1]["close"]
    daily = aggregate_bars(XAU, "1d", 3, lookback_start(XAU, "1d", 3, latest), latest)
    assert [bar["ts"] for bar in daily] == [_ts(16, 0), _ts(17, 0), _ts(18, 0)]
    assert daily[-1]["close"] == five["close"]
