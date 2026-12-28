"""Read-only sibling roles on the disposable venue database."""
import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError

from fd_paper_trading.api.replica import create_replica
from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange.access import Login
from fd_paper_trading.paper_exchange.models import Wallet
from fd_paper_trading.paper_exchange.replication import Replication, shared_stream
from test_paper_exchange import BASE, NOW, order, submit, user, venue, wallet


async def eventually(check):
    async with asyncio.timeout(8):
        while not check():
            await asyncio.sleep(.025)


@asynccontextmanager
async def sibling(v):
    state = v.app.state
    runtime = state.exchange_runtime
    url = state.db.engine.url.render_as_string(hide_password=False)
    async with AsyncExitStack() as cleanup:
        if not runtime.leader:
            await runtime.wait_for_leadership()
            cleanup.push_async_callback(runtime.stop)
            bus = state.replication = Replication(state, runtime.lease, writer=True)
            await bus.start()
            cleanup.push_async_callback(bus.close)
        replica = create_replica(url, instance=state.exchange_instance, lease=runtime.lease)
        replica.state.exchange_clock = v.clock
        await cleanup.enter_async_context(replica.router.lifespan_context(replica))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=replica), base_url="http://test") as client:
            yield replica, client


@asynccontextmanager
async def private_socket(replica, headers):
    inbound, outbound = asyncio.Queue(), asyncio.Queue()
    scope = dict(type="websocket", scheme="ws", path=BASE + "/stream", query_string=b"", headers=[])
    task = asyncio.create_task(replica(scope, inbound.get, outbound.put))
    try:
        await inbound.put({"type": "websocket.connect"})
        hello = json.dumps(dict(type="subscribe", token=headers["Authorization"].split()[1]))
        await inbound.put({"type": "websocket.receive", "text": hello})
        assert (await asyncio.wait_for(outbound.get(), 5))["type"] == "websocket.accept"
        yield outbound
    finally:
        await inbound.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 5)


def test_replica_rejects_out_of_scope_database():
    with pytest.raises(ValueError):
        create_replica("sqlite+aiosqlite://", instance=uuid4(), lease=uuid4())


async def test_replica_only_exposes_authenticated_receipts_and_read_only_snapshots(venue):
    v = venue
    state = v.app.state
    first = await wallet(v)
    uid = UUID(first["user"]["id"])
    cmd = order()
    placed = await submit(v, cmd)
    path = BASE + "/commands/" + cmd["request_id"]
    other = await user(v.client)
    async with state.db.session_factory.begin() as db:
        await db.execute(update(Login).values(last_seen=1))
    async with sibling(v) as (app, client):
        assert (await client.get("/health")).json()["mode"] == "read_replica"
        assert (await client.get(path)).status_code == 401
        receipt = await client.get(path, headers=v.auth)
        assert receipt.status_code == 200
        assert receipt.json()["result"] == dict(placed, replayed=True)
        assert (await client.get(path, headers=other)).json()["result"] is None
        for route in [BASE + "/portfolio", BASE + "/orders", "/api/v1/auth/register", "/docs"]:
            assert (await client.get(route, headers=v.auth)).status_code == 404
            assert (await client.post(route, headers=v.auth)).status_code == 404
        async with app.state.db.session_factory() as db:
            assert await db.scalar(text("SHOW transaction_read_only")) == "on"
            with pytest.raises(DBAPIError):
                await db.execute(update(Login).values(last_seen=2))
        async with private_socket(app, v.auth) as frames:
            frame = json.loads((await asyncio.wait_for(frames.get(), 4))["text"])
            assert frame["account"]["sequence"] == placed["sequence"]
            async with state.db.session_factory.begin() as db:
                assert await db.scalar(select(Login.last_seen).where(Login.user_id == uid)) == 1
                await db.execute(delete(Login).where(Login.user_id == uid))
            while True:
                event = await asyncio.wait_for(frames.get(), 4)
                if event["type"] == "websocket.close":
                    assert event["code"] == 4401
                    break
            assert (await client.get(path, headers=v.auth)).status_code == 401


async def test_only_commits_notify_and_listener_loss_clears_cache(venue):
    v, state = venue, venue.app.state
    uid = UUID((await wallet(v))["user"]["id"])
    async with sibling(v) as (app, _):
        feed = app.state.exchange_feed
        bus = app.state.replication
        old = await feed.account(uid, NOW, stream=True)
        async with state.db.session_factory() as db:
            row = await db.get(Wallet, uid)
            row.sequence += 1
            await db.flush()
            await db.rollback()
        async with state.db.session_factory.begin() as db:
            async with db.begin_nested() as savepoint:
                row = await db.get(Wallet, uid)
                row.sequence += 1
                await db.flush()
                await savepoint.rollback()
        assert not state.replication._changed
        assert state.replication.sent == bus.received == 0
        placed = await submit(v, order())
        await eventually(lambda: bus.received > 0)
        assert (await feed.account(uid, NOW, stream=True))["sequence"] == placed["sequence"] > old["sequence"]
        connection = bus.connection
        connection.terminate()
        await eventually(lambda: bus.leader and bus.connection is not connection)
        assert bus.reconnects == 1
        received = bus.received
        await submit(v, order())
        await eventually(lambda: bus.received > received)


async def test_same_owner_budget_across_siblings_and_control_disconnect(venue):
    v = venue
    uid = UUID((await wallet(v))["user"]["id"])
    async with sibling(v) as (first, _), sibling(v) as (second, _):
        bus = first.state.replication
        async with AsyncExitStack() as grants:
            for target in [first, first, first, second, second, v.app]:
                await grants.enter_async_context(shared_stream(target.state, uid))
            for target in [first, second, v.app]:
                with pytest.raises(APIError) as exc:
                    await grants.enter_async_context(shared_stream(target.state, uid))
                assert exc.value.status_code == 429
            await grants.enter_async_context(shared_stream(second.state, uuid4()))
        async with private_socket(first, v.auth) as frames:
            assert (await asyncio.wait_for(frames.get(), 4))["type"] == "websocket.send"
            bus.connection.terminate()
            assert (await asyncio.wait_for(frames.get(), 4))["code"] == 1013
        await eventually(lambda: bus.leader)
        async with shared_stream(first.state, uid):
            assert len(bus._held) == 1


async def test_previous_lease_cannot_serve_after_takeover(venue):
    v, runtime = venue, venue.app.state.exchange_runtime
    await wallet(v)
    async with sibling(v) as (app, client):
        lease = runtime.lease
        await runtime.stop()
        await runtime.wait_for_leadership()
        assert lease != runtime.lease
        assert (await client.get("/health")).status_code == 503
        assert (await client.get(f"{BASE}/commands/{uuid4()}", headers=v.auth)).status_code == 503
        async with v.app.state.db.session_factory() as db:
            login = await db.scalar(select(Login))
            assert not await app.state.exchange_feed.granted(login.user_id, login.id)
        await eventually(lambda: not app.state.replication.leader)
        async with private_socket(app, v.auth) as frames:
            assert (await asyncio.wait_for(frames.get(), 4))["code"] == 1013


async def test_workspace_or_lease_mismatch_never_starts_a_reader(venue, monkeypatch):
    state = venue.app.state
    url = state.db.engine.url.render_as_string(hide_password=False)
    async with sibling(venue):
        foreign = create_replica(url, instance=state.exchange_instance, lease=uuid4())
        with pytest.raises(RuntimeError, match="Inactive practice lease"):
            async with foreign.router.lifespan_context(foreign):
                pytest.fail("Unexpected lease")
        monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(uuid4()))
        wrong = create_replica(url, instance=state.exchange_instance, lease=state.exchange_runtime.lease)
        with pytest.raises(RuntimeError, match="workspace mismatch"):
            async with wrong.router.lifespan_context(wrong):
                pytest.fail("Unexpected workspace")
