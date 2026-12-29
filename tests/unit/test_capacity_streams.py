"""Fan-out driver protocol and cross-process measurement boundaries."""

import asyncio
import base64
import gzip
import json
import multiprocessing
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from aiohttp import web


@pytest.fixture
def streams(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import capacity_streams

    return capacity_streams


def test_merge_keeps_slowest_socket_and_private_order(streams):
    owners = [object(), object(), object()]
    first = dict(subscriptions=3, frames=30, min_frames=5, min_updates=3, max_stall_ms=520, max_gap_ms=411)
    second = dict(subscriptions=2, frames=15, min_frames=6, min_updates=2, max_stall_ms=630, max_gap_ms=179)
    part = (first, [(0, {"sequence": 3}), (2, {"sequence": 4})])
    total, rows = streams._combine([part, (second, [(1, {"sequence": 11})])], owners)
    assert total == dict(subscriptions=5, frames=45, min_frames=5, min_updates=2, max_stall_ms=630, max_gap_ms=411)
    assert [(s.owner, s.sequence) for s in rows] == list(zip(owners, [3, 11, 4]))
    with pytest.raises(RuntimeError, match="incomplete private"):
        streams._combine([part], owners)


async def test_driver_measures_loopback_frames_and_reaps_process(streams):
    owner = streams.Participant(uuid4(), {"Authorization": "Bearer local-synthetic-test"})
    profile = SimpleNamespace(streams=5, private=1, extra_tabs=1)
    before = {p.pid for p in multiprocessing.active_children()}
    connected = []

    async def respond(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        hello = await ws.receive_json()
        private = "token" in hello
        connected.append(private)
        assert hello["type"] == "subscribe"
        for index in range(1000):
            frame = {"market": {"time": index + 1, "detail": {"candles": [{}] * 240}}}
            packed = gzip.compress(json.dumps(frame).encode())
            if private:
                message = {"market_gzip": base64.b64encode(packed).decode("ascii")}
                page = {"sequence": 1, "user": {"id": str(owner.uid)}}
                if index == 0:
                    page["history"] = {"entries": [{"sequence": 1}]}
                message["account" if index == 0 else "account_delta"] = page
                assert hello["encoding"] == "market-gzip"
                await ws.send_json(message)
            else:
                assert hello["encoding"] == "gzip"
                await ws.send_bytes(packed)
            try:
                async with asyncio.timeout(.02):
                    await ws.receive()
                break
            except TimeoutError:
                continue
        return ws

    app = web.Application()
    app.router.add_get(streams.API + "/stream", respond)
    runner = web.AppRunner(app, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        async with streams.remote_streams([runner.addresses[0][1]], [owner], profile) as driver:
            assert len(connected) == 5 and sum(connected) == 2
            await driver.begin()
            await asyncio.sleep(.55)
            market, private = await driver.finish()
            assert market["subscriptions"] == 5 and market["min_updates"] > 0
            assert len(private) == 2
            assert all(s.owner is owner and s.sequence == 1 and s.frames == s.deltas > 0 for s in private)
    finally:
        await runner.cleanup()
    assert {p.pid for p in multiprocessing.active_children()} <= before
