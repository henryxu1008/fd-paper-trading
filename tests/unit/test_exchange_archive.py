"""Source adapters exercised entirely offline, without a wallet or database."""

import sys
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pandas as pd
import pytest

from fd_paper_trading.api.errors import APIError
from fd_paper_trading.paper_exchange import archive
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.public_data import PublicData

START = int(datetime(2024, 7, 3, tzinfo=UTC).timestamp())
HOUR = 3600
BTC = "BTCUSDT"
AAPL = "AAPLUSD"
VALUES = ["102.50", "110", "100", "105", "1.2500"]


def remote(*payloads):
    responses = [httpx.Response(200, json=page) for page in payloads]
    data = PublicData()
    data._get = AsyncMock(side_effect=responses)
    return archive.Archive(None, SimpleNamespace(name="public", data=data), None)


def candle(ts, *values):
    return [ts * 1000, *(values or VALUES), (ts + HOUR) * 1000 - 1]


def test_date_range_source_selection_and_session_boundaries():
    start, stop = archive.period(date(2024, 7, 3), date(2024, 7, 7), START + 5 * DAY)
    assert (start, stop) == (START, START + 5 * DAY)
    tape = remote().tape
    reference = archive.window(tape, AAPL, "1d", start, stop)
    assert reference.source == "yahoo_reference"
    # July 3 is a shortened trading day. July 4 and the weekend are closed.
    assert reference.expected() == [START, START + 2 * DAY]
    crypto = archive.window(tape, BTC, "1h", start, stop)
    assert crypto.source == "binance_spot"
    assert crypto.expected() == list(range(start, stop, HOUR))
    with pytest.raises(APIError):
        archive.window(tape, AAPL, "1h", start, stop)
    with pytest.raises(APIError):
        archive.window(tape, "XGUSD", "1d", start, stop)
    with pytest.raises(APIError):
        archive.window(tape, BTC, "1m", start, start + 7 * DAY).expected()


@pytest.mark.parametrize(("start", "end"), [
    (date(2024, 7, 3), date(2024, 7, 8)),  # No partial UTC day.
    (date(2024, 7, 4), date(2024, 7, 3)),
    (date(2020, 1, 1), date(2023, 1, 1)),  # 1097 inclusive days.
    (date(1999, 12, 31), date(2000, 1, 1)),
])
def test_period_rejects_invalid_or_partial_dates(start, end):
    with pytest.raises(APIError) as exc:
        archive.period(start, end, START + 5 * DAY)
    assert exc.value.code == "invalid_range"


async def test_binance_skips_cached_pages_and_requests_exclusive_stop():
    stop = START + DAY * 84  # 2016 hourly bars, three pages.
    store = remote([candle(START), candle(START + HOUR)], [candle(stop - HOUR)])
    window = archive.window(store.tape, BTC, "1h", START, stop)
    rows = await store._fetch(window, [START, stop - HOUR], window.expected())
    assert rows == {START: VALUES, stop - HOUR: VALUES}
    calls = store.tape.data._get.await_args_list
    assert len(calls) == 2
    for call, a, b in zip(calls, (START, START + 2000 * HOUR), (START + 1000 * HOUR, stop), strict=True):
        assert call.args == ("/klines",)
        assert call.kwargs["params"] == {
            "symbol": BTC, "interval": "1h", "limit": 1000,
            "startTime": a * 1000, "endTime": b * 1000 - 1,
        }


@pytest.mark.parametrize("payload", [
    {"error": "offline"}, ["bad row"], [candle(START)] * 1001,
    [candle(START + 1)], [candle(START - HOUR)], [candle(START + DAY)],
    [[START * 1000 + 1, *VALUES, (START + HOUR) * 1000 - 1]],
    [[START * 1000, *VALUES, (START + HOUR) * 1000]],
    [candle(START), candle(START)], [candle(START + HOUR), candle(START)],
    [candle(START, "101", "105", "103", "104", "10")],
    [candle(START, "NaN", *VALUES[1:])], [candle(START, None, *VALUES[1:])],
    *[[candle(START, *VALUES[:-1], volume)] for volume in ("-1", "Inf", "1e24", "1e-25")],
])
async def test_binance_malformed_page_cannot_be_persisted(payload):
    store = remote(payload)
    window = archive.window(store.tape, BTC, "1h", START, START + DAY)
    assert await store._fetch(window, window.expected(), window.expected()) == {}


@pytest.mark.parametrize("interrupted", [True, False])
async def test_validated_page_survives_later_outage_or_bad_page(interrupted):
    store = remote()
    second = START + 1000 * HOUR
    bad = httpx.Response(200, json=[candle(second), candle(second)])
    store.tape.data._get.side_effect = [httpx.Response(200, json=[candle(START)]),
                                        httpx.ReadTimeout("offline") if interrupted else bad]
    window = archive.window(store.tape, BTC, "1h", START, START + 43 * DAY)
    assert await store._fetch(window, window.expected(), window.expected()) == {START: VALUES}


async def test_outage_keeps_cached_data_and_marks_the_gap_without_synthetic_fill():
    store = remote()
    store._stored = AsyncMock(return_value={START: (VALUES, archive.Batch(0, None))})
    store.tape.data._get.side_effect = httpx.ReadTimeout("offline")
    result = await store.load(BTC, "1h", START, START + DAY)
    payload = result.export()
    assert payload["source"] == "binance_spot"
    assert payload["expected"] == 24 and payload["cached"] == 1
    assert payload["missing"] == list(range(START + HOUR, START + DAY, HOUR))
    assert payload["rows"] == [{"time": START, "revision": 0, **dict(zip(archive.FIELDS, VALUES))}]
    assert payload["batches"] == [dict(revision=0, recorded_at=None, count=1)]
    assert payload["gaps"] == [dict(start=START + HOUR, stop=START + DAY, count=23)]
    assert payload["fingerprint"] == archive.fingerprint([result])


def yahoo(monkeypatch, frame):
    download = Mock(return_value=frame)
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download))
    return download


async def test_yahoo_daily_labels_are_not_shifted_to_utc_and_bad_rows_are_missing(monkeypatch):
    frame = pd.DataFrame(
        [VALUES, ["NaN", *VALUES[1:]]], columns=["Open", "High", "Low", "Close", "Volume"],
        index=pd.DatetimeIndex(["2024-07-03", "2024-07-05"], tz="Asia/Tokyo"),
    )
    download = yahoo(monkeypatch, frame)
    store = remote()
    window = archive.window(store.tape, AAPL, "1d", START, START + 5 * DAY)
    rows = await store._fetch(window, window.expected(), window.expected())
    assert rows == {START: VALUES}
    assert download.call_args.args == ("AAPL",)
    params = download.call_args.kwargs
    assert params["start"] == date(2024, 7, 3) and params["end"] == date(2024, 7, 6)
    assert params["interval"] == "1d" and params["auto_adjust"] is False
    store.tape.data._get.assert_not_awaited()


@pytest.mark.parametrize("issue", ["missing_volume", "bad_index", "duplicate", "empty", "early", "late"])
async def test_yahoo_invalid_response_fails_closed(monkeypatch, issue):
    frame = pd.DataFrame([VALUES], columns=["Open", "High", "Low", "Close", "Volume"],
                         index=pd.DatetimeIndex(["2024-07-03"]))
    if issue == "missing_volume":
        frame = frame.drop(columns="Volume")
    elif issue == "bad_index":
        frame = frame.reset_index(drop=True)
    elif issue == "duplicate":
        frame = pd.concat([frame, frame])
    elif issue in ("early", "late"):
        frame.index += pd.Timedelta(days=-1 if issue == "early" else 1)
    else:
        frame = frame.iloc[:0]
    yahoo(monkeypatch, frame)
    store = remote()
    window = archive.window(store.tape, AAPL, "1d", START, START + DAY)
    assert await store._fetch(window, [START], [START]) == {}
