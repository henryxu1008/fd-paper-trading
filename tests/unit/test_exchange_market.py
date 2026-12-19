"""Cross-view invariants for the synthetic public market."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from fd_paper_trading.paper_exchange.catalogue import DAY, PAIRS, TICK, TIMEFRAMES
from fd_paper_trading.paper_exchange.market import (
    candles, first_crossing, price_at, quote_at, snapshot,
)

MONDAY = int(datetime(2026, 12, 21, tzinfo=UTC).timestamp())
NOW = MONDAY + 38_482


def test_catalogue_and_order_book_share_the_last_observation():
    summary = snapshot(NOW)
    assert len(summary["markets"]) == 27
    for item in summary["markets"]:
        pair = PAIRS[item["symbol"]]
        details = snapshot(NOW + 1, pair)["detail"]
        last = details["trades"][0]
        assert last["price"] == details["candles"][-1]["close"] == item["price"]
        assert last["time"] == item["observed_at"] == NOW
        assert Decimal(item["low"]) <= Decimal(item["price"]) <= Decimal(item["high"])
        for side, field in [("asks", "ask"), ("bids", "bid")]:
            levels = details["book"][side]
            assert len(levels) == 12 and levels[0]["price"] == item[field]
            assert Decimal(item[field]) == getattr(quote_at(pair, NOW), field)
            prices = [Decimal(order["price"]) for order in levels]
            assert prices == sorted(set(prices), reverse=side == "bids")
            total = Decimal(0)
            for level in levels:
                total += Decimal(str(level["quantity"]))
                assert total == Decimal(str(level["total"]))


@pytest.mark.parametrize("timeframe", TIMEFRAMES)
def test_partial_candle_uses_exactly_the_past_minute_rows(timeframe):
    pair = PAIRS["DOGEUSDT"]
    result = candles(pair, NOW, timeframe, 5)
    last = result[-1]
    minutes = candles(pair, NOW, "1m", (NOW - last["time"]) // 60 + 1)
    assert last["open"] == minutes[0]["open"]
    assert Decimal(last["close"]) == price_at(pair, NOW)
    assert Decimal(last["high"]) == max(Decimal(row["high"]) for row in minutes)
    assert Decimal(last["low"]) == min(Decimal(row["low"]) for row in minutes)
    assert last["volume"] == pytest.approx(sum(row["volume"] for row in minutes))
    assert all(b["time"] - a["time"] == TIMEFRAMES[timeframe] for a, b in zip(result, result[1:]))
    assert candles(pair, NOW + 200_000, timeframe, 5)
    assert result == candles(pair, NOW, timeframe, 10)[-5:]


def test_weekend_freezes_commodity_prints_and_reopens_without_fake_weekend_candles():
    pair = PAIRS["XAUUSD"]
    friday_last = MONDAY - DAY * 2 - TICK
    assert pair.last_tick(MONDAY - 1) == friday_last
    assert pair.is_open(friday_last) and not pair.is_open(friday_last + TICK)
    assert price_at(pair, friday_last) == price_at(pair, MONDAY - 101)
    assert PAIRS["BTCUSDT"].is_open(MONDAY - 100)
    bars = candles(pair, MONDAY, "1m", 2)
    assert [b["time"] for b in bars] == [friday_last + TICK - 60, MONDAY]
    assert first_crossing(pair, friday_last, MONDAY - 1, Decimal("9000"), below=True) is None


@pytest.mark.parametrize("below", (True, False))
def test_trigger_replays_first_inclusive_price_crossing_even_between_polls(below):
    pair = PAIRS["BTCUSDT"]
    prices = [(ts, price_at(pair, ts)) for ts in range(NOW + TICK, NOW + 7200, TICK)]
    edge = (min if below else max)(price for _, price in prices)
    expected = next(ts for ts, price in prices if price == edge)
    assert first_crossing(pair, NOW, NOW + 7199, edge, below=below) == expected
    assert first_crossing(pair, NOW, expected - 1, edge, below=below) is None
