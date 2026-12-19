"""Run the real scheduler and HTTP instrumentation against disposable PostgreSQL."""

import asyncio
import json
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.paper_exchange.jobs import BoundedJobs
from fd_paper_trading.paper_exchange.runtime import Runtime
from fd_paper_trading.paper_exchange.telemetry import Telemetry
from test_exchange_security import ADMIN, api_token, login, role
from test_paper_exchange import BASE, NOW, order, submit, user, venue, wallet


async def test_trace_correlates_order_without_disclosing_request_or_user(venue):
    v = venue
    identity = (await wallet(v, await user(v.client)))["user"]
    await role(v, identity["email"])
    auth = await login(v, identity["email"])
    key = await api_token(v, auth)
    for path in ("/traces", "/metrics"):
        assert (await v.client.get(ADMIN + path)).status_code == 401
        for denied in (key, v.auth):
            assert (await v.client.get(ADMIN + path, headers=denied)).status_code == 403

    body = order(quantity="0.001", time_in_force="IOC")
    response = await v.client.post(BASE + "/orders", json=body, headers=v.auth)
    assert response.status_code == 200
    trace = response.headers["x-trace-id"]
    page = await v.client.get(ADMIN + "/traces", params={"trace_id": trace}, headers=auth)
    assert page.headers["cache-control"] == "no-store"
    parent, child = page.json()["items"]
    assert parent["operation"] == "POST /orders" and child["operation"] == "order.execute"
    assert parent["trace"] == child["trace"] == trace
    assert parent["parent"] is None and child["parent"] == parent["id"]
    assert (await v.client.get(ADMIN + "/traces?trace_id=bad", headers=auth)).status_code == 422
    other_id = str(uuid4())
    await v.client.get(BASE + "/messages/" + other_id, headers=v.auth)
    await v.client.get(BASE + "/accounting/entries/98765432", headers=v.auth)
    spans = await v.client.get(ADMIN + "/traces", headers=auth)
    metrics = await v.client.get(ADMIN + "/metrics", headers=auth)
    assert metrics.headers["cache-control"] == "no-store" and "text/plain" in metrics.headers["content-type"]
    assert "paper_operation_seconds_count" in metrics.text and "paper_cache_accesses" in metrics.text
    for secret in [identity["email"], identity["id"], other_id, "98765432", body["request_id"], response.json()["id"]]:
        assert secret not in metrics.text + spans.text
    assert "/accounting/entries/{sequence}" in spans.text
    assert len(spans.json()["items"]) <= 50


async def settled(runtime):
    async with asyncio.timeout(5):
        while not all(job.runs for job in runtime.cycles.values()):
            await asyncio.sleep(.01)


async def test_one_scheduler_per_database_failure_isolation_and_recovery(venue, monkeypatch):
    state = venue.app.state
    runtime = state.exchange_runtime
    rival = Runtime(venue.app)
    match = AsyncMock(side_effect=RuntimeError("private detail"))
    check = AsyncMock(return_value=5)
    monkeypatch.setattr(state.exchange_sweeper, "sweep", match)
    monkeypatch.setattr(state.exchange_accounting, "sweep", check)
    await runtime.start()
    try:
        await runtime.start()
        await settled(runtime)
        runtime.scheduler.pause()
        with pytest.raises(RuntimeError, match="active scheduler"):
            await rival.start()
        report = runtime.snapshot()
        assert report["alerts"] == ["settlement"]
        assert report["jobs"]["accounting"]["processed"] == 5
        assert "private detail" not in json.dumps(list(state.telemetry.recent.rows))
        assert b'paper_alert_active{reason="settlement"} 1.0' in state.telemetry.export(report)
        match.side_effect = None
        match.return_value = (3, 0)
        await runtime.run("settlement")
        assert runtime.snapshot()["alerts"] == []
        assert runtime.cycles["settlement"].failures == 1
        venue.clock.now += 60
        assert "settlement" in runtime.snapshot()["alerts"]
        # Lost leadership must stop acceptance until the database is reachable.
        await runtime._connection.close()
        assert (await venue.client.get("/health")).status_code == 503
        assert (await venue.client.get(BASE + "/markets")).status_code == 503
        await runtime.run("settlement")
        assert runtime.leader and (await venue.client.get("/health")).status_code == 200
    finally:
        await runtime.stop()
    assert not runtime.leader
    await rival.start()
    try:
        await settled(rival)
        assert rival.snapshot()["alerts"] == []
    finally:
        await rival.stop()


async def test_overlapping_cycles_and_restart_never_fill_a_twap_slice_twice(venue, monkeypatch):
    v = venue
    state = v.app.state
    runtime = state.exchange_runtime
    await submit(v, order(quantity="0.03", limit_price="200000", twap_slices=3, twap_interval=4))
    v.clock.now += 4
    entered, release = asyncio.Event(), asyncio.Event()
    owner = UUID((await wallet(v))["user"]["id"])
    monkeypatch.setattr(state.exchange_sweeper, "_pending", AsyncMock(return_value=({owner}, set(), set(), set())))
    original = state.exchange_sweeper.sweep

    async def hold():
        entered.set()
        await release.wait()
        return await original()

    monkeypatch.setattr(state.exchange_sweeper, "sweep", hold)
    monkeypatch.setattr(state.exchange_accounting, "sweep", AsyncMock(return_value=0))
    await runtime.start()
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        runtime.scheduler.pause()
        await runtime.run("settlement")
        release.set()
        async with asyncio.timeout(30):
            while runtime.cycles["settlement"].running:
                await asyncio.sleep(.01)
        assert runtime.cycles["settlement"].runs == 1
        position, = (await wallet(v))["active"]
        assert position["plan"]["released_slices"] == 2
    finally:
        release.set()
        await runtime.stop()
    # No scheduler state is carried forward. Only the persisted order cursor is used.
    runtime = Runtime(v.app)
    await runtime.start()
    try:
        async with asyncio.timeout(30):
            while runtime.cycles["settlement"].runs == 0:
                await asyncio.sleep(.01)
        rows = (await wallet(v))["history"]["entries"]
        fills = [r["time"] for r in rows if r["kind"] == "BUY"]
        assert sorted(fills) == [NOW, NOW + 4]
    finally:
        await runtime.stop()


async def test_compute_limit_survives_cancel_and_traces_are_bounded():
    metrics = Telemetry()
    gate = BoundedJobs("probe", metrics, capacity=1)
    started, finished = asyncio.Event(), asyncio.Event()

    async def work():
        started.set()
        await finished.wait()

    caller = asyncio.create_task(gate.submit(uuid4(), work))
    await started.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert len(gate.pending) == 1
    finished.set()
    await gate.drain()
    assert not gate.pending and metrics.recent.rows[0]["operation"] == "compute.probe"
    for _ in range(220):
        with metrics.operation("probe"):
            pass
    assert len(metrics.recent.rows) == 192
    metrics.provider.shutdown()


async def test_scheduler_lock_loss_cancels_inflight_work_and_releases_resources(venue, monkeypatch):
    state = venue.app.state
    runtime = state.exchange_runtime
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def waiting():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(state.exchange_sweeper, "sweep", waiting)
    monkeypatch.setattr(state.exchange_accounting, "sweep", AsyncMock(return_value=0))
    await runtime.start()
    try:
        await asyncio.wait_for(entered.wait(), 5)
        runtime.scheduler.pause()
        await runtime._connection.close()
        await asyncio.wait_for(cancelled.wait(), 5)
        assert not runtime.leader and "lease" in runtime.snapshot()["alerts"]
        await runtime.run("accounting")
        assert runtime.leader and runtime.cycles["settlement"].failed
    finally:
        await runtime.stop()


async def test_partial_startup_unwinds_when_another_service_owns_database(venue, monkeypatch):
    app = venue.app
    rival = Runtime(app)
    state = app.state
    monkeypatch.setattr(state.exchange_sweeper, "sweep", AsyncMock(return_value=(0, 0)))
    monkeypatch.setattr(state.exchange_accounting, "sweep", AsyncMock(return_value=0))
    stopped = AsyncMock(wraps=state.stop_sweeper.stop)
    disconnected = AsyncMock(wraps=state.realtime.stop)
    monkeypatch.setattr(state.stop_sweeper, "stop", stopped)
    monkeypatch.setattr(state.realtime, "stop", disconnected)
    await rival.start()
    try:
        with pytest.raises(RuntimeError, match="active scheduler"):
            async with app.router.lifespan_context(app):
                pytest.fail("Duplicate venue started")
        stopped.assert_awaited_once()
        disconnected.assert_awaited_once()
    finally:
        await rival.stop()


async def test_public_cycles_backoff_and_cache_invalidation(venue, monkeypatch):
    from fd_paper_trading.paper_exchange.recording import RecordedTape

    app, state = venue.app, venue.app.state
    tape = RecordedTape()
    state.public_quotes = True
    state.exchange_tape = tape
    for method in ("start", "stop", "prune", "publish"):
        monkeypatch.setattr(tape, method, AsyncMock(return_value=0))
    monkeypatch.setattr(state.exchange_sweeper, "sweep", AsyncMock(return_value=(0, 0)))
    monkeypatch.setattr(state.exchange_accounting, "sweep", AsyncMock(return_value=0))
    monkeypatch.setattr(tape.data, "refresh_comparisons", AsyncMock(side_effect=ValueError()))
    monkeypatch.setattr(tape.data, "refresh_references", AsyncMock(return_value=False))
    runtime = Runtime(app)
    await runtime.start()
    try:
        await settled(runtime)
        runtime.scheduler.pause()
        assert runtime.snapshot()["alerts"] == ["comparisons"]
        await runtime.run("comparisons")
        assert tape.data.refresh_comparisons.await_count == 1
        venue.clock.now += 200
        assert runtime.snapshot()["jobs"]["references"]["status"] == "ok"
        assert "feed" in runtime.snapshot()["alerts"]
        tape.data.refresh_comparisons.side_effect = None
        await runtime.run("comparisons")
        assert "comparisons" not in runtime.snapshot()["alerts"]
        # A reader can see a second before the market transaction commits.
        monkeypatch.setattr(tape, "snapshot", AsyncMock(side_effect=lambda *args: {"markets": [], "time": tape.revision}))
        before = await state.exchange_feed.market(NOW, None, "1m", 240)
        assert before["time"] == 0
        tape.revision += 1
        after = await state.exchange_feed.market(NOW, None, "1m", 240)
        assert after["time"] == 1
    finally:
        await runtime.stop()
        await state.exchange_feed.close()
