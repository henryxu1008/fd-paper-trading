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
from fd_paper_trading.paper_exchange.models import CandleRecord, ResearchReport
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


async def test_portfolio_reproduction_is_private_cached_versioned_and_idempotent(venue, monkeypatch):
    v = venue
    member = dict(template="sma_cross", grid={"fast": [2, 3], "slow": [5], "quantity": [0.001]}, weight_pct=40)
    original = await run(v, settings(companions=[member]))
    result = original["result"]
    assert result["engine"] == "6.2"
    assert [m["template"] for m in result["members"]] == ["dca", "sma_cross"]
    assert [m["validation"]["candidates"] for m in result["members"]] == [2, 2]
    for entry in result["dataset"]:
        assert entry["revision"] == 1 and entry["revisions"] == [1]
        assert len(entry["fingerprint"]) == 64
        assert len(entry["provenance_fingerprint"]) == 64
    assert [row["symbol"] for row in result["dataset"]] == ["BTCUSDT", "ETHUSDT"]
    cached = v.app.state.exchange_lab.archive
    monkeypatch.setattr(cached, "_fill", AsyncMock(side_effect=AssertionError("Reproduction must be read-only")))
    data = {**original["settings"], "replay_of": original["id"], "request_id": str(uuid4())}
    other = await v.client.post(BASE + "/research", headers=await user(v.client), json=data)
    assert other.status_code == 404
    assert (await run(v, dict(data, fee_bps=20), 400))["error"]["code"] == "invalid_strategy"
    replay = await run(v, data)
    assert replay["version"] == 2 and replay["settings"]["replay_of"] == original["id"]
    assert replay["result"] == result and replay["fingerprint"] == original["fingerprint"]
    assert await run(v, data) == replay
    cached._fill.assert_not_awaited()


async def test_reproduction_rejects_replaced_batch_mutated_price_and_cache_gaps(venue, monkeypatch):
    v = venue
    report = await run(v, settings())
    archive = v.app.state.exchange_lab.archive
    monkeypatch.setattr(archive, "_fetch", AsyncMock(side_effect=AssertionError("Cannot replace missing evidence")))
    sessions = v.app.state.db.session_factory
    for defect in ("revision", "price", "missing"):
        async with sessions.begin() as session:
            candle = await session.scalar(select(CandleRecord).where(CandleRecord.symbol == "BTCUSDT").order_by(
                CandleRecord.ts).limit(1))
            if defect == "revision":
                candle.revision = 2
            elif defect == "price":
                candle.revision = 1
                candle.ohlcv = ["10"] * 5
            else:
                await session.delete(candle)
        data = dict(report["settings"], replay_of=report["id"], request_id=str(uuid4()))
        assert (await run(v, data, 409))["error"]["code"] == "feed_stale"
        deviation = await v.client.get(BASE + "/research/" + report["id"] + "/deviation", headers=v.auth)
        assert deviation.status_code == 409 and deviation.json()["error"]["code"] == "feed_stale"
    archive._fetch.assert_not_awaited()
    items = (await v.client.get(BASE + "/research", headers=v.auth)).json()["items"]
    assert [item["id"] for item in items] == [report["id"]]


async def test_per_candle_provenance_changes_even_with_the_same_batch_set_and_prices(venue, monkeypatch):
    v = venue
    start = int(datetime(2026, 12, 1, tzinfo=UTC).timestamp())
    archive = v.app.state.exchange_lab.archive
    await archive.load("BTCUSDT", "1d", start, start + 2 * DAY)
    config = settings(timeframe="1d", symbols=["BTCUSDT"], end="2026-12-03", train_bars=0, test_bars=0,
                      grid={"interval_bars": [2], "quantity": [0.001]})
    report = await run(v, config)
    [dataset] = report["result"]["dataset"]
    assert dataset["revisions"] == [1, 2]
    monkeypatch.setattr(archive, "_fill", AsyncMock(side_effect=AssertionError("Cache only")))
    path = BASE + "/research/" + report["id"] + "/deviation"
    for defect in ("revision", "recorded_at"):
        async with v.app.state.db.session_factory.begin() as session:
            middle = await session.scalar(select(CandleRecord).where(CandleRecord.ts == start + DAY))
            # Change [1,1,2] to [1,2,2]. Then restore [1,1,2] but alter one timestamp.
            middle.revision = 2 if defect == "revision" else 1
            if defect == "recorded_at":
                middle.recorded_at += 1
        cached = await archive.load("BTCUSDT", "1d", start, start + 3 * DAY, cached_only=True)
        assert cached.export()["fingerprint"] == dataset["fingerprint"]
        assert {batch.revision for batch in cached.origins.values()} == {1, 2}
        data = dict(config, replay_of=report["id"], request_id=str(uuid4()))
        assert (await run(v, data, 409))["error"]["code"] == "feed_stale"
        deviation = await v.client.get(path, headers=v.auth)
        assert deviation.status_code == 409 and deviation.json()["error"]["code"] == "feed_stale"


async def test_legacy_report_keeps_original_details_and_can_be_reproduced_by_content(venue):
    v = venue
    data = settings(symbols=["BTCUSDT"])
    report = await run(v, data)
    legacy = {k: val for k, val in report["result"].items() if k not in ("engine", "members", "dataset")}
    async with v.app.state.db.session_factory.begin() as session:
        row = await session.scalar(select(ResearchReport))
        assert "replay_of" not in row.settings and "companions" not in row.settings
        row.result = legacy
    path = BASE + "/research/" + report["id"]
    assert (await v.client.get(path, headers=v.auth)).json()["result"] == legacy
    assert (await run(v, data))["result"] == legacy
    again = await run(v, settings(symbols=["BTCUSDT"], replay_of=report["id"]))
    assert again["result"] == report["result"]
    repeated = await run(v, settings(symbols=["BTCUSDT"], replay_of=again["id"]))
    assert repeated["result"] == again["result"]
    assert repeated["settings"]["replay_of"] == again["id"]
    assert (await v.client.get(path + "/deviation", headers=v.auth)).status_code == 200
    async with v.app.state.db.session_factory.begin() as session:
        candle = await session.scalar(select(CandleRecord).limit(1))
        candle.ohlcv = ["10"] * 5
    stale = await v.client.get(path + "/deviation", headers=v.auth)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "feed_stale"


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
    # A fill posted after the report, with an execution time inside the
    # original bar, must be counted against the same frozen opening price.
    v.clock.now = NOW + 60
    await submit(v, order(quoted_at=v.clock.now))
    v.clock.now = NOW + DAY
    updated = (await v.client.get(path, headers=v.auth)).json()
    assert updated["fills"] == updated["matched"] == 3
    assert updated["rows"][0]["expected"] == buy["expected"]
    assert updated["rows"][1:] == result["rows"]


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
