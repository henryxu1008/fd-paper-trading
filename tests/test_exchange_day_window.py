"""Offline reference chart and 24h statistics acceptance."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from fd_paper_trading.paper_exchange import trial_quotes
from fd_paper_trading.paper_exchange.catalogue import PAIRS
from fd_paper_trading.paper_exchange.day_window import COUNT, GRACE, INTERVAL, STEP, DayWindow, reference_stats
from fd_paper_trading.paper_exchange.trial_tape import TrialTape

END = 1_798_640_100
GOLD = "XAUUSD"
FX = "EURUSD"


def candles(end=END):
    for i in range(COUNT):
        yield dict(time=end - (COUNT - i) * STEP, high="110", low="90", open="100", close="101", volume=0.25)


def test_window_is_closed_and_exact_and_never_prolonged_by_a_new_tick():
    rows = list(candles())
    rows[1].update(low="8", high="1000")
    rows[-1]["close"] = "99.125"
    bars = [dict(rows[0], time=END - 86400 - STEP, high="2000"), *rows, dict(rows[0], time=END, low="1")]
    window = DayWindow.from_bars(bars, END + STEP - 1)
    stats = reference_stats(window, END + STEP + GRACE - 1)
    assert stats == dict(high="1000", low="8", volume=COUNT / 4, change="-0.875", change_pct=-0.875,
                         statistics=dict(through=END, count=COUNT, expected=COUNT, interval=INTERVAL, status="ready"))
    for at, status in [(END - 1, "waiting"), (END + STEP + GRACE, "delayed")]:
        expired = reference_stats(window, at)
        assert expired["statistics"]["status"] == status
        assert all(expired[key] is None for key in ("high", "low", "volume", "change", "change_pct"))


def test_incomplete_windows_price_and_volume_have_distinct_provenance():
    rows = list(candles())
    for bars in [[], rows[1:], rows[:-1], [rows[0], *rows[2:]], [rows[0], *rows[:-1]]]:
        stats = reference_stats(DayWindow.from_bars(bars, END), END)
        assert stats["statistics"]["status"] == "gap" and stats["change_pct"] is None
    assert DayWindow.from_bars([dict(row, volume=0) for row in rows], END).values["volume"] == 0
    rows[0]["volume"] = None
    stats = reference_stats(DayWindow.from_bars(rows, END), END)
    assert stats["volume"] is None and stats["change_pct"] == 1


async def test_background_and_chart_share_aggregate_without_altering_ledger_or_eligibility(monkeypatch):
    data = trial_quotes.TrialPublicData()
    tape = TrialTape(data=data)
    now = END + 30
    monkeypatch.setattr(trial_quotes.time, "time", lambda: now)
    data._receive("fx", [dict(market="EUR/USD", mark="100", index="100", updatedAt=now * 1000)], now)
    data._receive("xyz", [dict(coin="xyz:GOLD", time=now * 1000,
                              levels=[[dict(px="99.9", sz=1)], [dict(px="100.1", sz=1)]])], now)
    await tape.record(Mock(commit=AsyncMock(), scalars=AsyncMock()), now)
    before = tape.frame(GOLD, now)
    requests = []

    async def get(req):
        requests.append(req.url.path)
        if FX in req.url.path:
            page = dict(data=[dict(bar, time=bar["time"] * 1000 + 45) for bar in candles()])
        else:
            page = [dict(s="xyz:GOLD", i=INTERVAL, t=b["time"] * 1000, o=b["open"], h=b["high"],
                         l=b["low"], c=b["close"], v=b["volume"]) for b in candles()]
        return httpx.Response(200, json=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as data.client:
        for _ in range(5):
            for symbol in (FX, GOLD):
                assert data.candles(PAIRS[symbol], INTERVAL, 5) == []
        await asyncio.gather(*data.loading.values())
        assert sorted(requests) == [f"/bars/{s}/{INTERVAL}" for s in (FX, GOLD)]
        view = await tape.snapshot(now, None, INTERVAL, 10)
        rows = {row["symbol"]: row for row in view["markets"]}
        assert len(rows) == 26 and rows[GOLD]["volume"] == COUNT / 4
        assert rows[FX]["volume"] is None and rows[FX]["change_pct"] == rows[GOLD]["change_pct"] == 1
        assert rows[GOLD]["price"] == "100" and rows[GOLD]["statistics"]["through"] == END
        assert tape.frame(GOLD, now).mark == before.mark and tape.frame(GOLD, now).tradable == before.tradable
        assert not tape.frame(GOLD, now + 6).tradable and not tape.frame(FX, now + 11).tradable
        assert not any("statistics" in entry[1] for entry in tape.latest.values())


async def test_late_close_has_one_shared_retry_and_short_chart_refresh_preserves_complete_stats(monkeypatch):
    data = trial_quotes.TrialPublicData()
    complete = DayWindow.from_bars(list(candles()), END)
    data.windows = dict.fromkeys(data.reference_provider.tickers, complete)
    data.windows[FX] = DayWindow.from_bars(list(candles())[:-1], END)
    now = END + 119
    monkeypatch.setattr(trial_quotes.time, "time", lambda: now)
    calls = []

    async def get(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"data": []})

    async def stop(delay):
        if delay > 5:
            raise asyncio.CancelledError

    async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as data.client:
        for elapsed in (119, 120, 240, 500):
            now = END + elapsed
            data.bars.clear()
            with monkeypatch.context() as patch:
                patch.setattr(asyncio, "sleep", stop)
                with pytest.raises(asyncio.CancelledError):
                    await data._warm_windows()
            await asyncio.gather(*data.loading.values())
            assert len(calls) == int(elapsed >= 120)
        data.windows[FX] = complete
        await data._seed(FX, INTERVAL, [])
        assert data.windows[FX] == complete
        now = END + STEP + 10
        await data._seed(FX, INTERVAL, [])
        assert data.windows[FX].values is None
        assert data.windows[FX].end == END + STEP


async def test_cold_start_warms_all_references_without_visitors_and_skips_current_windows(monkeypatch):
    data = trial_quotes.TrialPublicData()
    data.candles = Mock()
    data.windows[GOLD] = DayWindow.from_bars(list(candles()), END)
    monkeypatch.setattr(trial_quotes.time, "time", lambda: END + 10)

    async def stop(delay):
        if delay > 5:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await data._warm_windows()
    requested = [call.args[0].symbol for call in data.candles.call_args_list]
    assert len(requested) == 15 and set(requested) == set(data.reference_provider.tickers) - {GOLD}
