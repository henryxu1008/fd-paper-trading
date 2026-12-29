"""Opt-in stream lifecycle, recovery and account isolation on disposable PostgreSQL."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from fd_paper_trading.paper_exchange import venue_orders, venue_streams as streams
from fd_paper_trading.paper_exchange.runtime import Runtime
from fd_paper_trading.paper_exchange.sandbox import Sandbox, Snapshot
from fd_paper_trading.paper_exchange.venue_accounts import VenueEvent, VenueSnapshot, accounts
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_refresh import Source, sources
from fd_paper_trading.paper_exchange.venue_socket import Observation
from fd_paper_trading.persistence.models import User
from test_exchange_connections import call, configure as demo_config, intent, remote
from test_exchange_venue_accounts import configure, entry, event
from test_exchange_venue_execution import YES, account, desk, post, rehearse, ticket
from test_paper_exchange import venue

# The shared account fixture normally stubs this property for HTTP-only tests.
_elected_leader = Runtime.leader


@pytest.fixture
async def stream_account(account, monkeypatch):
    state = account.state
    runtime = state.exchange_runtime
    monkeypatch.setattr(Runtime, "leader", _elected_leader)
    try:
        # Elect a real writer against disposable PostgreSQL. Drive the manager
        # manually so neither the public feed nor periodic work ever starts.
        await asyncio.wait_for(runtime.wait_for_leadership(), timeout=10)
        assert runtime.leader and runtime.lease is not None
        with monkeypatch.context() as worker:
            worker.setattr(runtime, "scheduler", object())
            yield account
    finally:
        # Only the mock account uses public mode. The underlying tape is synthetic.
        monkeypatch.setattr(state, "public_quotes", False)
        await runtime.stop()


async def until(predicate):
    async with asyncio.timeout(10):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_stream_opt_in_catches_up_before_writes_and_coalesces_repeated_fills(stream_account, configure, monkeypatch):
    v = stream_account
    await rehearse(v)
    state, client = v.state, v.client_stub
    assert not await sources(state)
    configure(entry(v.uid, id="desk", max_order="100", max_daily="150", write_env="FD_FIXTURE_WRITER",
                    private_stream=True))
    before = await desk(v)
    assert before["stream"]["phase"] == "stopped" and not before["writable"]
    await post(v, "sync")
    await post(v, "arm", YES, 409)
    feed = asyncio.Queue()
    cancelled = asyncio.Event()
    async def listen(notify):
        notify("connected")
        try:
            while True:
                notify(await feed.get())
        finally:
            cancelled.set()

    client.listen.side_effect = listen
    rt = state.exchange_runtime
    manager = streams.Streams(rt)
    monkeypatch.setattr(rt, "streams", manager)
    monkeypatch.setattr(streams, "COALESCE", 0.03)
    try:
        assert await manager.reconcile() == (1, 0)
        worker, = manager.workers.values()
        await until(lambda: worker.phase == "live")
        assert (await desk(v))["writable"]
        await post(v, "arm", YES)
        await post(v, "orders", ticket())
        client.fetch.return_value = Snapshot("filled", "42", "0.001")
        client.read.return_value["events"] = [event("fill", order_id="42", product="spot")]
        for _ in range(100):
            feed.put_nowait("orders")
        await until(lambda: worker.updates == 100 and client.fetch.await_count == 1)
        await until(lambda: not worker.changed.is_set() and client.read.await_count >= 3)
        async with state.db.session_factory() as db:
            async with asyncio.timeout(10):
                while not await db.scalar(select(VenueEvent.event_key)):
                    await asyncio.sleep(0.02)
        feed.put_nowait("account")
        await until(lambda: worker.updates == 101 and client.read.await_count >= 4)
        info = await desk(v)
        assert info["orders"][0]["status"] == "filled" and len(info["events"]) == 1
        assert info["stream"]["updates"] == 101
        assert client.read.await_count < 8
        client.place.assert_awaited_once()
        client.cancel.assert_not_awaited()
        # Rotation drops the old worker immediately, even if its socket has not closed yet.
        monkeypatch.setenv("FD_FIXTURE_READER_KEY", "rotated-test")
        assert not (await desk(v))["writable"]
        configure()
        assert await manager.reconcile() == (0, 0) and cancelled.is_set()
        assert not manager.workers and worker.task.done()
    finally:
        await manager.stop()


@pytest.mark.parametrize("notice", ["account", "orders", "during_reservation"])
async def test_any_notification_blocks_new_risk_before_rest_starts(account, configure, monkeypatch, notice):
    v = account
    configure(entry(v.uid, id="desk", max_order="100", max_daily="150", write_env="FD_FIXTURE_WRITER",
                    private_stream=True))
    worker = streams.Stream(v.state, None, None)
    worker.phase, worker.last_ok = "live", streams.monotonic()
    manager = SimpleNamespace(status=lambda key: worker.status(), stop=AsyncMock())
    monkeypatch.setattr(v.state.exchange_runtime, "streams", manager)
    await rehearse(v)
    await post(v, "sync")
    await post(v, "arm", YES)
    assert (await desk(v))["writable"]

    if notice == "during_reservation":
        reserve = venue_orders.reserve

        async def invalidate(*args):
            result = await reserve(*args)
            worker.notify("account")
            return result

        monkeypatch.setattr(venue_orders, "reserve", invalidate)
    else:
        worker.notify(notice)
    await post(v, "orders", ticket(), 409)
    assert worker.changed.is_set() and not worker.pending
    current = await desk(v)
    assert current["stream"]["phase"] == "recovering" and not current["writable"]
    assert not current["orders"]
    v.client_stub.place.assert_not_awaited()


async def test_late_rest_history_holds_cursor_until_pushed_fill_is_verified(account, configure):
    v = account
    configure(entry(v.uid, private_stream=True))
    source, = await sources(v.state)
    events = v.client_stub.read.return_value["events"]
    events.append(event("order", product="spot", status="partial", filled="0.1"))
    assert await source.refresh(v.state, True)
    expected = Observation("spot", "BTCUSDT", "473", "filled", Decimal("1"))
    async with v.state.db.session_factory() as db:
        key = (source.owner, source.binding)
        before = await db.get(VenueSnapshot, key)
        cursor = before.cursor
        assert not await source.refresh(v.state, True, (expected,))
        await db.refresh(before)
        assert not before.data["complete"] and before.cursor == cursor
        events[0].update(status="open", filled="0")
        assert not await source.refresh(v.state, True, (expected,))
        order = await db.get(VenueEvent, (*key, expected.key))
        assert order.data["status"] == "partial" and order.data["filled"] == "0.1"
        events[0].update(status="filled", filled="1")
        assert await source.refresh(v.state, True, (expected,))
        await db.refresh(order)
        assert order.data["status"] == "filled"


def test_pending_terminal_notification_survives_late_partial_before_rest():
    worker = streams.Stream(None, None, None)
    final = Observation("spot", "BTCUSDT", "473", "filled", Decimal("1"))
    partial = Observation("spot", "BTCUSDT", "473", "partial", Decimal("0.1"))
    worker.notify("orders", [final, partial])
    assert worker.pending == {final.key: final}
    assert worker.phase == "recovering"
    assert not final.verified("filled", "0.1")
    assert not final.verified("filled", "2")
    assert partial.verified("filled", "2")
    canceled = Observation("spot", "BTCUSDT", "473", "canceled", Decimal("0"))
    assert not canceled.verified("canceled", None)
    assert canceled.verified("canceled", "0.00")


def test_stalled_initial_catchup_is_visible_even_without_a_successful_refresh(monkeypatch):
    # Subtracting this fractional start from its deadline rounds down.
    now = 50.0005
    monkeypatch.setattr(streams, "monotonic", lambda: now)
    worker = streams.Stream(None, None, None)
    worker.notify("connected")
    now = worker.started + streams.STALE - 0.000001
    assert worker.status()["phase"] == "recovering"
    now = worker.started + streams.STALE
    assert worker.status()["phase"] == "delayed"
    assert worker.status()["synced_at"] is None


async def test_inactive_owners_and_wrong_uid_never_subscribe(account, configure):
    v = account
    configure(entry(v.uid, private_stream=True))
    source, = await sources(v.state)
    v.client_stub.identity.return_value = "888"
    with pytest.raises(VenueError, match="auth"):
        await source.authorize(v.state)
    v.client_stub.listen.assert_not_awaited()
    async with v.state.db.session_factory.begin() as db:
        await db.execute(update(User).where(User.id == v.uid).values(is_active=False))
    assert not await sources(v.state)
    with pytest.raises(VenueError, match="disabled"):
        await source.authorize(v.state)


async def test_demo_subscription_only_refreshes_bound_orders_and_dies_on_leader_loss(venue, remote, monkeypatch):
    v = venue
    owner = (await call(v))["owner_id"]
    demo_config(monkeypatch, owner, "OKX")
    monkeypatch.setenv("FD_SANDBOX_OKX_STREAM", "1")
    placed = await call(v, "/okx/orders", intent())
    remote.fetch.return_value = Snapshot("filled", "1234", "0.002")
    stopped = asyncio.Event()

    async def listener(self, notify):
        try:
            notify("connected")
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(Sandbox, "listen", listener)
    state = v.app.state
    rt = Runtime(v.app)
    monkeypatch.setattr(state, "exchange_runtime", rt)
    try:
        await rt.start()
        await until(lambda: remote.fetch.await_count == 1)
        worker, = rt.streams.workers.values()
        await until(lambda: worker.phase == "live")
        info = await call(v)
        assert info["orders"][0]["request_id"] == placed["request_id"]
        assert info["orders"][0]["status"] == "filled"
        assert next(c for c in info["connections"] if c["venue"] == "okx")["stream"]["phase"] == "live"
        rt.scheduler.pause()
        await rt._connection.close()
        await asyncio.wait_for(stopped.wait(), timeout=5)
        assert not rt.leader
        remote.cancel.assert_not_awaited()
        remote.place.assert_awaited_once()
    finally:
        await rt.stop()


async def test_worker_reconnects_and_requires_a_new_catchup(monkeypatch):
    state = SimpleNamespace(exchange_runtime=SimpleNamespace(leader=True))
    recovered = asyncio.Event()
    release = asyncio.Event()
    client, source = AsyncMock(), AsyncMock()
    source.authorize.return_value = client
    first = True
    async def listen(notify):
        nonlocal first
        notify("connected")
        if first:
            first = False
            await until(lambda: worker.phase == "live")
            raise RuntimeError("sensitive connection error")
        await asyncio.Event().wait()

    async def refresh(runtime, orders, pending):
        assert runtime is state and orders
        if source.refresh.await_count == 2:
            recovered.set()
            await release.wait()
        return True

    client.listen.side_effect = listen
    source.refresh.side_effect = refresh
    worker = streams.Stream(state, source, asyncio.Semaphore(1))
    monkeypatch.setattr(streams, "COALESCE", 0.02)
    task = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(recovered.wait(), 8)
        assert worker.reconnects == 1 and worker.status()["phase"] == "recovering"
        release.set()
        await until(lambda: worker.phase == "live")
        worker.last_ok -= 200
        assert worker.status()["phase"] == "delayed"
        assert "sensitive" not in str(worker.status())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert worker.status()["phase"] == "stopped"


async def test_disabled_or_wrong_environment_never_resolves_live_key(account, configure):
    v = account
    configure(entry(v.uid, private_stream=True))
    a, = accounts(v.uid)
    key = Source.live(a)
    v.state.public_quotes = False
    assert not await sources(v.state)
    with pytest.raises(VenueError, match="disabled"):
        await key.authorize(v.state)
    v.client_stub.identity.assert_not_awaited()
    configure(entry(v.uid))
    with pytest.raises(VenueError, match="configuration"):
        key.resolve()
