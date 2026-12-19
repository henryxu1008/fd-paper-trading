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


def test_combined_stream_validates_depth_and_preserves_kline_range():
    from fd_paper_trading.paper_exchange.public_data import PublicData, parse_book

    with pytest.raises(ValueError, match="Crossed"):
        parse_book({"asks": [["12", "1"]], "bids": [["12", "1"]]})
    with pytest.raises(ValueError, match="Unsorted"):
        parse_book({"asks": [["12", "1"], ["11", "1"]], "bids": [["10", "1"]]})
    feed = PublicData()
    pair = PAIRS["BTCUSDT"]
    feed.accept({"stream": "btcusdt@depth20", "data": {
        "lastUpdateId": 1, "asks": [["101", "1.1234569"]], "bids": [["99", "2"]],
    }}, NOW)
    assert not list(feed.observations(NOW))
    ticker = {"E": NOW * 1000, "c": "100", "h": "108", "l": "92", "o": "94", "v": "134"}
    feed.accept({"stream": "btcusdt@ticker", "data": ticker}, NOW)
    row = dict(feed.observations(NOW))[pair.symbol]
    assert row["book"]["asks"][0]["quantity"] == 1.123456
    assert not list(feed.observations(NOW + 7))
    k = {"t": NOW // 60 * 60000, "i": "1m", "o": "97", "h": "108", "l": "92", "c": "100", "v": "14"}
    for ts, high in [(NOW, "108"), (NOW - 1, "104")]:
        feed.accept({"stream": "btcusdt@kline_1m", "data": {"E": ts * 1000, "k": dict(k, h=high)}}, NOW)
    assert feed.candles(pair, "1m", 3)[-1]["high"] == "108"


async def test_public_bars_do_not_block_an_executable_snapshot():
    import asyncio
    import httpx
    from fd_paper_trading.paper_exchange.recording import RecordedTape

    tape = RecordedTape()
    pair = PAIRS["BTCUSDT"]
    release = asyncio.Event()

    async def seed(request):
        await release.wait()
        return httpx.Response(200, json=[[NOW * 1000, "50", "55", "45", "52", "100"]])

    async with httpx.AsyncClient(transport=httpx.MockTransport(seed)) as client:
        tape.data.client = client
        snapshot = await asyncio.wait_for(tape.snapshot(NOW, pair, "1m", 30), timeout=1)
        assert snapshot["detail"]["candles"] == []
        assert not next(m for m in snapshot["markets"] if m["symbol"] == pair.symbol)["open"]
        assert next(m for m in snapshot["markets"] if m["symbol"] == "XGUSD")["source"] == "unavailable"
        release.set()
        await asyncio.gather(*tape.data.loading.values())
        assert tape.data.candles(pair, "1m", 30)[-1]["close"] == "52"


@pytest.mark.parametrize("status", [503, 429, 403])
async def test_public_rest_switches_only_for_transport_outages(status):
    import httpx
    from fd_paper_trading.paper_exchange.public_data import PublicData

    hosts = []

    def response(request):
        hosts.append(request.url.host)
        return httpx.Response(status if len(hosts) == 1 else 200, json={"serverTime": 123})

    data = PublicData()
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as data.client:
        if status == 503:
            assert (await data._get("/time")).json()["serverTime"] == 123
            assert hosts == ["data-api.binance.vision", "api.binance.com"]
        else:
            with pytest.raises(httpx.HTTPStatusError):
                await data._get("/time")
            assert hosts == ["data-api.binance.vision"]
        with pytest.raises(ValueError):
            await data._get("/unrelated")


async def test_public_stream_reconnects_on_alternate_transport_without_reusing_a_book(monkeypatch):
    import asyncio
    import time
    from contextlib import asynccontextmanager

    import httpx
    from fd_paper_trading.paper_exchange import public_data

    attempts = []
    feed = public_data.PublicData()
    feed.books["BTCUSDT"] = 1, NOW, {}
    feed.tickers["BTCUSDT"] = NOW, NOW, {}

    @asynccontextmanager
    async def connection(url, **kwargs):
        attempts.append(url)
        if len(attempts) == 1:
            raise TimeoutError
        assert not feed.books and not feed.tickers
        raise asyncio.CancelledError
        yield

    def clock(request):
        return httpx.Response(200, json={"serverTime": int(time.time() * 1000)})

    monkeypatch.setattr(public_data, "connect", connection)
    async with httpx.AsyncClient(transport=httpx.MockTransport(clock)) as feed.client:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(feed.stream(), 5)
    assert attempts[0].startswith(public_data.WSS)
    assert attempts[1] == attempts[0].replace(public_data.WSS, public_data.BACKUP_WSS)
