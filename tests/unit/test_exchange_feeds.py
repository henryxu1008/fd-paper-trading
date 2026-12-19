"""Deterministic clocks and local providers only. These tests never open a network socket."""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import httpx
import pandas as pd
import pytest

from fd_paper_trading.paper_exchange import market, public_data
from fd_paper_trading.paper_exchange.catalogue import PAIRS
from fd_paper_trading.paper_exchange.recording import RecordedTape, executable
from fd_paper_trading.paper_exchange.sessions import has_trading_day, public_session
from fd_paper_trading.paper_exchange.tape import SYNTHETIC, session_open


def epoch(value):
    return int(datetime.fromisoformat(value + "+00:00").timestamp())


NOW = epoch("2026-03-09T13:30")
BTC = PAIRS["BTCUSDT"]
APPLE = PAIRS["AAPLUSD"]


def db():
    return Mock(commit=AsyncMock(), scalars=AsyncMock())


def publish(data, now, price=100, bid=99, ask=101, age=0):
    data.accept({"stream": "btcusdt@ticker", "data": {
        "E": (now - age) * 1000, "c": price, "o": 99, "h": 105, "l": 95, "v": 1,
    }}, now)
    data.accept({"stream": "btcusdt@depth20", "data": {
        "lastUpdateId": now, "bids": [[bid, 2]], "asks": [[ask, 1]],
    }}, now)


def test_calendars_early_close_holiday_dst_and_weekend_reopening():
    assert not has_trading_day(APPLE, date(2026, 7, 3))
    assert has_trading_day(BTC, date(2026, 7, 4))
    assert not has_trading_day(PAIRS["XGUSD"], date(2026, 7, 6))
    closed = public_session(APPLE.symbol, epoch("2026-11-27T18:00"))
    assert not closed["open"] and closed["next_open"] == epoch("2026-11-30T14:30")
    assert public_session(APPLE.symbol, epoch("2026-11-27T17:59"))["close"] == epoch("2026-11-27T18:00")
    assert not public_session(APPLE.symbol, epoch("2026-03-06T13:30"))["open"]
    assert public_session(APPLE.symbol, NOW)["open"]
    sunday = epoch("2026-03-08T21:00")
    assert public_session("EURUSD", sunday)["open"]
    assert public_session("EURUSD", sunday)["close"] == epoch("2026-03-13T21:00")
    assert not public_session("XAUUSD", sunday)["open"]
    assert public_session("XAUUSD", sunday + 3600)["open"]
    assert not public_session("WTIUSD", sunday + 86400)["open"]
    assert not session_open(RecordedTape(), APPLE, epoch("2026-07-03T16:00"))
    assert session_open(SYNTHETIC, APPLE, epoch("2026-07-03T16:00"))
    local = market._summary(APPLE, sunday)
    assert local["session"]["next_open"] == epoch("2026-03-09T00:00")
    assert local["quality"] == "closed" and local["index_price"] is None
    assert local["price"] == local["last_price"] == local["mark_price"]


async def test_secondary_is_spot_only_monotonic_and_cannot_replace_stale_execution(monkeypatch):
    tape = RecordedTape()
    monkeypatch.setattr(public_data.time, "time", lambda: NOW)
    good = dict(instType="SPOT", instId="BTC-USDT", last="102", ts=str(NOW * 1000))

    def tickers(request):
        assert str(request.url) == public_data.OKX_TICKERS + "?instType=SPOT"
        return httpx.Response(200, json={"code": "0", "data": [
            dict(good, instType="SWAP"), dict(good, instId="BTC-USD"), dict(good, last="NaN"), good,
            dict(good, last="5000", ts=str((NOW - 1) * 1000)),
            dict(good, instId="ETH-USDT", ts=str((NOW + 1) * 1000)),
            dict(good, instId="ADA-USDT", ts=str((NOW - 31) * 1000)),
        ]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(tickers)) as tape.data.client:
        await tape.data.refresh_comparisons()
    assert tape.data.comparisons == {BTC.symbol: (NOW, Decimal(102))}
    waiting = tape._summary(BTC, NOW)
    assert waiting["comparison_price"] == "102" and waiting["quality"] == "waiting"
    assert not waiting["open"] and waiting["index_price"] is None
    publish(tape.data, NOW + 0.1)
    tape.data.accept({"stream": "btcusdt@aggTrade", "data": {
        "E": NOW * 1000 + 250, "a": 1, "T": NOW * 1000 + 249, "p": "100.5", "q": "1", "m": False,
    }}, NOW + 0.25)
    await tape.record(db(), NOW)
    row = tape._summary(BTC, NOW)
    assert row["index_source"] == "binance_okx" and row["deviation_pct"] == 2
    assert (row["last_price"], row["index_price"], row["mark_price"]) == ("100.5", "101", "100")
    assert row["price"] == row["mark_price"] and row["bid"] == "99" and row["ask"] == "101"
    stale = tape._summary(BTC, NOW + 6)
    assert stale["quality"] == "stale" and stale["age_seconds"] == 6 and not stale["open"]
    assert stale["comparison_price"] == "102" and stale["index_price"] is None
    assert tape._summary(BTC, NOW + 31)["comparison_price"] is None


async def test_reconnect_during_commit_invalidates_book_until_next_committed_sample():
    tape = RecordedTape()
    session = db()
    publish(tape.data, NOW)

    async def disconnected():
        tape.data.connection += 1

    session.commit.side_effect = disconnected
    await tape.record(session, NOW)
    assert not tape.frame(BTC.symbol, NOW).tradable
    assert tape._summary(BTC, NOW)["quality"] == "stale"
    publish(tape.data, NOW + 1)
    assert not tape.frame(BTC.symbol, NOW + 1).tradable
    await tape.record(db(), NOW + 1)
    assert tape.frame(BTC.symbol, NOW + 1).tradable


@pytest.mark.parametrize("bad", ["depth", "ticker", "divergent", "late"])
async def test_anomalies_never_enter_replay_or_replace_last_valid_mark(bad):
    tape = RecordedTape()
    session = db()
    publish(tape.data, NOW)
    await tape.record(session, NOW)
    if bad == "divergent":
        tape.data.comparisons[BTC.symbol] = NOW, Decimal("104")
    publish(tape.data, NOW + 9, bid=65 if bad == "depth" else 99, price=110 if bad == "ticker" else 100,
            age=7 if bad == "late" else 0)
    await tape.record(session, NOW + 9)
    session.add.assert_called_once()
    row = tape._summary(BTC, NOW + 9)
    assert not row["open"] and row["index_price"] is None and row["mark_price"] == "100"
    assert row["quality"] == ("stale" if bad == "late" else "anomaly")
    tape.data.comparisons.clear()
    publish(tape.data, NOW + 10)
    await tape.record(session, NOW + 10)
    assert tape._summary(BTC, NOW + 10)["quality"] == "ok"


async def test_reference_contract_blocks_preopen_future_and_changed_instrument():
    class Fixture:
        source = "fixture"
        tickers = {"AAPLUSD": "AAPL", "BTCUSDT": "BTC"}
        ts = NOW

        def fetch(self):
            bars = pd.DataFrame(dict(Open=[100], High=[101], Low=[99], Close=[100], Volume=[2]),
                                index=pd.to_datetime([self.ts], unit="s", utc=True))
            return {"AAPLUSD": bars, "BTCUSDT": bars}

    provider = Fixture()
    tape = RecordedTape(provider)
    provider.ts = NOW + 60
    assert not public_data._reference_data(provider, NOW)
    provider.ts = NOW
    tape.data.references = public_data._reference_data(provider, NOW)
    assert set(tape.data.references) == {APPLE.symbol}
    session = db()
    await tape.record(session, NOW)
    sample = session.add.call_args.args[0]
    assert sample.data["executable"] and tape._summary(APPLE, NOW)["quality"] == "ok"
    assert not executable(APPLE.symbol, dict(sample.data, observed_at=NOW - 60), NOW)
    assert not executable(APPLE.symbol, sample.data, NOW + 181)
    assert tape._summary(APPLE, epoch("2026-03-09T20:00"))["quality"] == "closed"
    tape.ready.clear()
    assert tape._summary(APPLE, NOW)["quality"] == "stale"
    provider.tickers[APPLE.symbol] = "AAPL-other"
    provider.ts = NOW + 60
    tape.data.references = public_data._reference_data(provider, NOW + 60)
    await tape.record(session, NOW + 60)
    session.add.assert_called_once()
    assert tape._summary(APPLE, NOW + 60)["quality"] == "anomaly"
    session.scalars.return_value = [sample, Mock(at=NOW + 1, data=dict(sample.data, observed_at=NOW - 60))]
    replay = await tape.replay(session, APPLE.symbol, NOW - 1, NOW + 60)
    assert [frame.at for frame in replay] == [NOW]


def test_invalid_ohlc_rejected():
    with pytest.raises(ValueError, match="Inconsistent"):
        public_data.candle(NOW, 100, 99, 95, 96, 1)
