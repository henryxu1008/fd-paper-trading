"""Replay coverage and append-only history against disposable PostgreSQL, with no providers."""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import migrate
from fd_paper_trading.paper_exchange.archive import Archive
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.models import CandleRecord, RecordedQuote
from fd_paper_trading.paper_exchange.recording import RecordedTape
from test_paper_exchange import BASE, MONDAY, NOW, venue

BTC = "BTCUSDT"
QUALITY = BASE + "/recording-quality"
HISTORY = BASE + "/archive"


def timestamp(date):
    return int(datetime.fromisoformat(date + "+00:00").timestamp())


def recorded(v):
    store = v.app.state.exchange_lab.archive
    store.tape = RecordedTape()
    store.tape.data._get = AsyncMock(side_effect=AssertionError("offline"))
    return store


async def get(v, url, **params):
    response = await v.client.get(url, headers=v.auth, params=params)
    assert response.status_code == 200, response.text[:300]
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def quote(symbol, at, **changes):
    data = dict(price="100", book=dict(bids=[dict(price="99")], asks=[dict(price="101")]),
                source="binance_spot", executable=True, observed_at=at, received_at=at)
    return RecordedQuote(symbol=symbol, at=at, data=data | changes)


async def test_recordings_count_publications_separately_from_usable_and_depth_evidence(venue):
    v = venue
    store = recorded(v)
    start = NOW - 60
    async with store.sessions.begin() as session:
        session.add_all([
            quote(BTC, start - 1), quote(BTC, NOW), quote("ETHUSDT", start + 1),
            quote(BTC, start, depth_event_ms=start * 1000),
            quote(BTC, start + 2),  # Legacy receipt, usable for manual replay only.
            quote(BTC, start + 3, executable=False),
            quote(BTC, start + 4, received_at=start - 2),
            quote(BTC, start + 5, source="other"),
        ])
    result = await get(v, QUALITY, symbol=BTC, minutes=1)
    assert result == dict(symbol=BTC, source="binance_spot", reference=None, mode="recorded",
                          start=start, stop=NOW, step=1, expected=60, closed=0,
                          observed=4, usable=2, unverified_depth=1, missing=56,
                          gaps=[dict(start=start + 1, stop=start + 2, count=1),
                                dict(start=start + 5, stop=NOW, count=55)])
    async with store.sessions() as session:
        replay = await store.tape.replay(session, BTC, start - 1, NOW - 1)
        assert [r.quote.ts_event for r in replay] == [start, 0]
    prior = await get(v, QUALITY, symbol=BTC, minutes=1, until=start)
    assert prior["observed"] == 1 and prior["stop"] == start
    store.tape.data._get.assert_not_awaited()


async def test_recordings_pin_reference_ticker_deduplicate_minutes_and_exclude_early_close(venue):
    v = venue
    store = recorded(v)
    symbol = "AAPLUSD"
    close = timestamp("2026-11-27T18:00")
    ref = dict(source="yahoo_reference", reference="AAPL")
    async with store.sessions.begin() as session:
        session.add_all([
            quote(symbol, close - 180, **ref),
            quote(symbol, close - 179, executable=False, **ref),
            quote(symbol, close - 120, source=ref["source"], reference="OLD"),
            quote(symbol, close - 60, observed_at=close - 241, **ref),
            quote(symbol, close, **ref),
        ])
    result = await get(v, QUALITY, symbol=symbol, minutes=5, until=close + 155)
    assert result == dict(symbol=symbol, **ref, mode="recorded", start=close - 180, stop=close + 120,
                          step=60, expected=3, closed=2, observed=2, usable=1, unverified_depth=0,
                          missing=1, gaps=[dict(start=close - 120, stop=close - 60, count=1)])
    holiday = await get(v, QUALITY, symbol=symbol, until=timestamp("2026-07-03T16:00"))
    assert holiday["closed"] == 15 and not holiday["gaps"] and holiday["expected"] == 0
    unavailable = await get(v, QUALITY, symbol="XGUSD")
    assert unavailable["mode"] == "unavailable" and not unavailable["gaps"]
    assert unavailable["expected"] == unavailable["closed"] == 0


async def test_synthetic_slots_are_reproducible_without_claiming_recordings(venue):
    result = await get(venue, QUALITY, symbol="EURUSD", minutes=2, until=MONDAY + 61)
    assert result == dict(symbol="EURUSD", source="local_synthetic", reference=None, mode="synthetic",
                          start=MONDAY - 60, stop=MONDAY + 60, step=2, expected=30, closed=30,
                          observed=0, usable=30, unverified_depth=0, missing=0, gaps=[])


async def test_recording_reader_requires_login_and_bounded_completed_windows(venue):
    v = venue
    params = dict(symbol=BTC)
    assert (await v.client.get(QUALITY, params=params)).status_code == 401
    for changes in (dict(minutes=16), dict(minutes=0), dict(until=NOW + 1), dict(until=-1), dict(symbol="BADUSD")):
        response = await v.client.get(QUALITY, params=params | changes, headers=v.auth)
        assert response.status_code in (400, 422), response.text


async def test_history_cache_inspection_legacy_provenance_and_pinned_backfill(venue):
    v = venue
    store = recorded(v)
    start = timestamp("2024-07-03T00:00")
    params = dict(symbol="AAPLUSD", timeframe="1d", start="2024-07-03", end="2024-07-08")
    values = ["100", "101", "99", "100", "1"]
    async with store.sessions.begin() as session:
        for source in ("yahoo_reference:AAPL", "yahoo_reference:OLD"):
            session.add(CandleRecord(source=source, symbol="AAPLUSD", timeframe="1d", ohlcv=values,
                                     ts=start if source.endswith("AAPL") else start + 2 * DAY))
    store._fetch = AsyncMock(return_value={start: ["200"] * 5, start + 2 * DAY: values})
    initial = await get(v, HISTORY, cached_only=True, **params)
    store._fetch.assert_not_awaited()
    assert initial["source"] == "yahoo_reference" and initial["reference"] == "AAPL"
    assert initial["expected"] == 3 and initial["closed"] == 3 and initial["cached"] == 1
    assert initial["gaps"] == [dict(start=start + i * DAY, stop=start + (i + 1) * DAY, count=1)
                               for i in (2, 5)]
    assert initial["revision"] == initial["added"] == 0
    assert initial["batches"] == [dict(revision=0, recorded_at=None, count=1)]
    filled = await get(v, HISTORY, **params)
    assert filled["revision"] == filled["added"] == filled["cached"] == 1
    assert filled["missing"] == [start + 5 * DAY]
    assert filled["rows"][0] == initial["rows"][0]
    assert filled["rows"][1]["revision"] == 1 and filled["batches"][1]["recorded_at"] > 0
    store._fetch.return_value = {start + 5 * DAY: values}
    final = await get(v, HISTORY, **params)
    assert final["revision"] == 2 and not final["missing"]
    assert final["batches"][:2] == filled["batches"] and final["rows"][:2] == filled["rows"]
    assert final["fingerprint"] != filled["fingerprint"]
    restart = Archive(store.sessions, RecordedTape(), None)
    saved = (await restart.load("AAPLUSD", "1d", start, start + 6 * DAY, cached_only=True)).export()
    assert saved == final | dict(cached=3, added=0)


async def test_independent_writers_share_revision_order_and_readers_do_not_wait_for_download(venue):
    store = recorded(venue)
    other = Archive(store.sessions, store.tape, None)
    start = MONDAY - 3 * DAY
    args = (BTC, "1d", start, MONDAY)
    ready = asyncio.Barrier(3)
    release = asyncio.Event()

    async def fetch(price, extra):
        await ready.wait()
        await release.wait()
        return {start: [price] * 5, extra: [price] * 5}

    store._fetch = lambda *_: fetch("100", start + DAY)
    other._fetch = lambda *_: fetch("200", start + DAY * 2)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        writers = [group.create_task(s.load(*args)) for s in (store, other)]
        await ready.wait()
        assert (await store.load(*args, cached_only=True)).missing == [start, start + DAY, start + 2 * DAY]
        release.set()
    assert sorted(t.result().added for t in writers) == [1, 2]
    async with store.sessions() as session:
        records = (await session.scalars(select(CandleRecord).order_by(CandleRecord.ts))).all()
    assert len(records) == 3 and records[0].revision == 1
    assert sorted(r.revision for r in records) == [1, 1, 2]
    for task in writers:
        result = task.result().export()
        assert result["rows"][0]["open"] == records[0].ohlcv[0]
        assert result["cached"] + result["added"] == len(result["rows"])
    saved = (await other.load(*args, cached_only=True)).export()
    assert [b["count"] for b in saved["batches"]] == [2, 1]
    assert saved["added"] == 0 and saved["revision"] == 2


async def test_recording_read_during_backfill_and_one_revision_for_all_pages(venue):
    v = venue
    store = recorded(v)
    downloading = asyncio.Event()
    release = asyncio.Event()

    async def fetch(w, missing, expected):
        downloading.set()
        await release.wait()
        return {ts: ["1"] * 5 for ts in missing}

    store._fetch = fetch
    params = dict(symbol=BTC, timeframe="1m", start="2026-12-20", end="2026-12-20")
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        archive = group.create_task(get(v, HISTORY, **params))
        await downloading.wait()
        try:
            result = await get(v, QUALITY, symbol=BTC, minutes=1)
            assert result["missing"] == result["expected"] == 60
        finally:
            release.set()
    history = archive.result()
    assert history["added"] == history["expected"] == 1440
    assert [batch["count"] for batch in history["batches"]] == [1440]
    assert all(row["revision"] == 1 for row in history["rows"])
    assert await get(v, HISTORY, cached_only=True, **params) == history | dict(added=0, cached=1440)


async def test_venue_history_migration_keeps_unknown_legacy_and_rollback_evidence(venue):
    db = venue.app.state.db
    previous = "venue_57_diagnostics"
    async with db.engine.connect() as conn:
        await conn.execute(text("CREATE TEMP TABLE exchange_candles "
                                "(source text, symbol text, timeframe text, ts bigint) ON COMMIT DROP"))
        await conn.execute(text("INSERT INTO exchange_candles VALUES ('local_synthetic', 'BTCUSDT', '1d', 1)"))
        with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
            await migrate.migrate(conn, db.exchange_source)
        await migrate.migrate(conn, db.exchange_source, previous)
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT revision IS NULL AND recorded_at IS NULL FROM exchange_candles"))
        await conn.execute(text("UPDATE exchange_candles SET revision=2, recorded_at=20"))
        await migrate.migrate(conn, db.exchange_source, previous)
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT revision=2 AND recorded_at=20 FROM exchange_candles"))
