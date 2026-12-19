"""Exercise source identity, reproducibility and privacy against disposable PostgreSQL."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select

from fd_paper_trading.paper_exchange.archive import Archive
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.models import ResearchReport
from fd_paper_trading.paper_exchange.public_data import PublicData
from test_paper_exchange import BASE, MONDAY, NOW, order, submit, user, venue, wallet


def settings(**kw):
    return dict(request_id=str(uuid4()), symbols=["BTCUSDT", "ETHUSDT"], timeframe="4h",
                start="2026-12-01", end="2026-12-10", budget="10000", template="dca",
                grid={"interval_bars": [2, 4], "quantity": [0.001]}, objective="return_pct",
                fee_bps=10, slippage_bps=3, delay_bars=1, participation_pct=10, train_bars=24, test_bars=12) | kw


async def run(v, data, status=200):
    response = await v.client.post(BASE + "/research", headers=v.auth, json=data)
    assert response.status_code == status, response.text[:500]
    return response.json()


async def test_archive_cache_restart_and_private_versions(venue):
    v = venue
    data = settings()
    url = BASE + "/archive"
    query = dict(symbol="BTCUSDT", timeframe="4h", start=data["start"], end=data["end"])
    assert (await v.client.get(url, params=query)).status_code == 401
    archive = (await v.client.get(url, params=query, headers=v.auth)).json()
    assert archive["expected"] == len(archive["rows"]) == 60 and not archive["missing"]
    assert archive["source"] == "local_synthetic"
    # New reader, no usable CPU or live price source.
    reader = Archive(v.app.state.db.session_factory, v.app.state.exchange_tape, None)
    reader._fetch = AsyncMock(side_effect=AssertionError("must use persisted rows"))
    first = archive["rows"][0]["time"]
    saved = (await reader.load("BTCUSDT", "4h", first, first + 10 * DAY)).export()
    assert saved["cached"] == 60 and saved["fingerprint"] == archive["fingerprint"]
    assert (await v.client.post(BASE + "/research", json=data)).status_code == 401
    old_balance = (await wallet(v))["available"]
    report = await run(v, data)
    assert report["version"] == 1 and report["settings"]["symbols"] == data["symbols"]
    assert len(report["result"]["windows"]) == 3
    assert await run(v, data) == report
    assert (await run(v, data | {"budget": "2000"}, 409))["error"]["code"] == "idempotency_conflict"
    fresh = await run(v, settings())
    assert fresh["version"] == 2 and fresh["result"] == report["result"]
    assert fresh["fingerprint"] == report["fingerprint"]
    assert (await wallet(v))["available"] == old_balance
    url = BASE + "/research"
    summaries = await v.client.get(url, headers=v.auth)
    assert summaries.headers["cache-control"] == "no-store"
    assert [item["version"] for item in summaries.json()["items"]] == [2, 1]
    assert all("result" not in item for item in summaries.json()["items"])
    assert (await v.client.get(url + "?before=2", headers=v.auth)).json()["items"][0]["stats"] == report["result"]["stats"]
    other = await user(v.client)
    assert (await v.client.get(url, headers=other)).json()["items"] == []
    path = url + "/" + report["id"]
    assert (await v.client.get(path, headers=v.auth)).json() == report
    for suffix in ("", "/deviation"):
        assert (await v.client.get(path + suffix, headers=other)).status_code == 404


async def test_deviation_tracks_own_fills_with_adverse_positive(venue):
    v = venue
    await submit(v, order())
    await submit(v, order(side="SELL"))
    await submit(v, order(), auth=await user(v.client))
    v.clock.now += DAY
    report = await run(v, settings(start="2026-12-21", end="2026-12-21", symbols=["BTCUSDT"],
                                   train_bars=0, test_bars=0, timeframe="1h"))
    path = BASE + "/research/" + report["id"] + "/deviation"
    result = (await v.client.get(path, headers=v.auth)).json()
    assert result["fills"] == result["matched"] == 2
    sell, buy = result["rows"]
    assert buy["side"] == "BUY" and sell["side"] == "SELL" and buy["time"] == NOW
    assert sell["expected"] == buy["expected"] > 0
    for row, sign in [(buy, 1), (sell, -1)]:
        assert row["bps"] == pytest.approx(sign * 10000 * (row["price"] / row["expected"] - 1))
    assert result["mean_bps"] == pytest.approx((buy["bps"] + sell["bps"]) / 2)


async def test_limits_and_missing_public_history_fail_closed(venue, monkeypatch):
    v = venue
    lab = v.app.state.exchange_lab
    for changes in [dict(end="2026-12-21"), dict(start="2020-01-01"),
                    dict(start="2026-01-01", timeframe="15m")]:
        await run(v, settings(**changes), 400)
    get = AsyncMock(return_value=httpx.Response(200, json=[]))
    public = SimpleNamespace(name="public", data=PublicData())
    public.data._get = get
    monkeypatch.setattr(lab.archive, "tape", public)
    failed = settings()
    assert (await run(v, failed, 409))["error"]["code"] == "feed_stale"
    get.assert_awaited_once()
    async with v.app.state.db.session_factory() as session:
        count = await session.scalar(select(func.count()).select_from(ResearchReport).where(
            ResearchReport.request_id == failed["request_id"]))
        assert count == 0


async def test_shared_archive_concurrent_gaps_and_teaching_weekend(venue):
    v = venue
    store = v.app.state.exchange_lab.archive
    start = MONDAY - 3 * DAY
    result = await store.load("EURUSD", "1d", start, MONDAY)
    assert len(result.bars) == 1 and result.bars[0].ts == start
    assert not result.missing
    data = PublicData()
    data._get = AsyncMock()
    public = Archive(v.app.state.db.session_factory, SimpleNamespace(name="public", data=data), None)
    ts = int(datetime(2021, 7, 1, tzinfo=UTC).timestamp())
    def bar(t, price):
        return [t * 1000, price, price, price, price, 1, (t + DAY) * 1000 - 1]
    data._get.side_effect = [httpx.Response(200, json=[bar(ts, 100)]),
                             httpx.Response(200, json=[bar(ts, 200), bar(ts + DAY, 300)])]
    a, b = await asyncio.gather(*(public.load("BTCUSDT", "1d", ts, ts + 2 * DAY) for _ in range(2)))
    a, b = sorted((a, b), key=lambda h: len(h.bars))
    assert a.missing == [ts + DAY] and [x.open for x in b.bars] == [100, 300]
    assert b.cached == 1 and b.missing == []
    assert (await public.load("BTCUSDT", "1d", ts, ts + 2 * DAY)).cached == 2
    assert data._get.await_count == 2
