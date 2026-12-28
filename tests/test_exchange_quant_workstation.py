"""Offline research receipts, snapshot locks and recovery in the local venue."""
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy import select

from fd_paper_trading.paper_exchange.laboratory import Laboratory
from fd_paper_trading.paper_exchange.models import CandleRecord, ResearchReport
from test_exchange_laboratory import run, settings
from test_paper_exchange import BASE, user, venue, wallet

URL = BASE + "/research"


async def lock(v, payload):
    response = await v.client.post(URL + "/lock", headers=v.auth, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


async def status(v, payload, auth=None):
    response = await v.client.get(URL + "/requests/" + payload["request_id"], headers=auth or v.auth)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()


async def test_lock_covers_configuration_and_each_archived_batch_before_first_run(venue, monkeypatch):
    v = venue
    payload = settings()
    assert (await v.client.post(URL + "/lock", json=payload)).status_code == 401
    manifest = await lock(v, payload)
    assert len(manifest["experiment_lock"]) == 64
    assert (await v.client.get(URL, headers=v.auth)).json()["items"] == []
    assert (await lock(v, dict(payload, request_id=str(uuid4())))) == manifest
    payload.update(experiment_lock=manifest["experiment_lock"])
    archive = v.app.state.exchange_lab.archive
    monkeypatch.setattr(archive, "_fill", AsyncMock(side_effect=AssertionError("cache only")))
    for change in (dict(fee_bps=50), dict(delay_bars=2), dict(objective="sharpe")):
        assert (await run(v, dict(payload, **change), 409))["error"]["code"] == "research_changed"
    async with v.app.state.db.session_factory.begin() as db:
        row = await db.scalar(select(CandleRecord).limit(1))
        row.recorded_at += 1
    assert (await run(v, payload, 409))["error"]["code"] == "research_changed"
    assert await status(v, payload) == {"state": "unknown"}
    assert not v.app.state.exchange_lab.running
    assert (await v.client.get(URL, headers=v.auth)).json()["items"] == []


async def test_disconnected_request_survives_in_worker_and_receipt_survives_restart(venue, monkeypatch):
    v, state = venue, venue.app.state
    original = state.exchange_lab
    other = await user(v.client)
    before = (await wallet(v))["sequence"]
    payload = settings()
    manifest = await lock(v, payload)
    payload.update(experiment_lock=manifest["experiment_lock"])
    entered, release = asyncio.Event(), asyncio.Event()
    snapshot = original.snapshot

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return await snapshot(*args, **kwargs)

    monkeypatch.setattr(original, "snapshot", delayed)
    task = asyncio.create_task(run(v, payload))
    try:
        async with asyncio.timeout(10):
            await entered.wait()
            assert await status(v, payload) == {"state": "checking"}
            assert await status(v, payload, other) == {"state": "unknown"}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        release.set()
    await original.runs.drain()
    assert not original.running
    restarted = Laboratory(state.db.session_factory, state.exchange_tape)
    monkeypatch.setattr(state, "exchange_lab", restarted)
    try:
        receipt = await status(v, payload)
        assert receipt["state"] == "saved" and receipt["version"] == 1
        assert receipt["experiment_lock"] == manifest["experiment_lock"]
        assert await status(v, payload, other) == {"state": "unknown"}
        monkeypatch.setattr(restarted.archive, "_fill", AsyncMock(side_effect=AssertionError("cache only")))
        report = await run(v, payload)
        assert report["id"] == receipt["id"]
        assert report["result"]["audit"]["experiment"] == manifest["experiment_lock"]
        assert report["fingerprint"] == manifest["fingerprint"]
        replay = await run(v, dict(payload, replay_of=report["id"], request_id=str(uuid4())))
        assert replay["version"] == 2 and report["result"] == replay["result"]
        assert (await wallet(v))["sequence"] == before
    finally:
        await original.close()
        await restarted.close()


async def test_restart_without_receipt_recomputes_from_pinned_inputs_and_detects_drift(venue, monkeypatch):
    v, state = venue, venue.app.state
    payload = settings()
    payload.update(experiment_lock=(await lock(v, payload))["experiment_lock"])
    original = state.exchange_lab
    restarted = Laboratory(state.db.session_factory, state.exchange_tape)
    monkeypatch.setattr(state, "exchange_lab", restarted)
    try:
        assert await status(v, payload) == {"state": "unknown"}
        monkeypatch.setattr(restarted.archive, "_fill", AsyncMock(side_effect=AssertionError("cache only")))
        report = await run(v, payload)
        async with state.db.session_factory.begin() as db:
            saved = await db.scalar(select(ResearchReport))
            saved.result = {**saved.result, "audit": {**saved.result["audit"], "output": "0" * 64}}
        replay = dict(payload, replay_of=report["id"], request_id=str(uuid4()))
        assert (await run(v, replay, 409))["error"]["code"] == "research_drift"
        assert await status(v, replay) == {"state": "unknown"}
        assert len((await v.client.get(URL, headers=v.auth)).json()["items"]) == 1
    finally:
        await original.close()
        await restarted.close()


async def test_fixed_replay_accepts_an_integral_grid_returned_by_a_browser(venue):
    v = venue
    payload = settings(budget="1000000", grid={"quantity": [1.0], "interval_bars": [2.0, 4.0]})
    manifest = await lock(v, payload)
    payload.update(experiment_lock=manifest["experiment_lock"])
    original = await run(v, payload)
    payload.update(request_id=str(uuid4()), replay_of=original["id"], grid={"quantity": [1], "interval_bars": [2, 4]})
    replay = await run(v, payload)
    assert replay["result"]["audit"] == original["result"]["audit"]
