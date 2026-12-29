"""Read-only sibling roles on the disposable venue database."""
import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from fd_paper_trading.api.replica import create_replica
from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange.access import Login
from fd_paper_trading.paper_exchange.models import EquityPoint, Wallet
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
        assert (await client.put(BASE + "/mobile/quick", headers=v.auth, json={})).status_code == 404
        for route in [BASE + "/mobile/quick", BASE + "/portfolio", BASE + "/orders", "/api/v1/auth/register", "/docs"]:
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


async def test_receipt_batch_joins_each_owner_and_live_session_in_one_snapshot(venue):
    v = venue
    other = await user(v.client)
    key = order()
    mine = await submit(v, key)
    theirs = await submit(v, dict(key, quantity="0.002"), auth=other)
    uid = UUID((await wallet(v, other))["user"]["id"])
    path = BASE + "/commands/" + key["request_id"]
    async with sibling(v) as (reader, client):
        statements = []
        engine = reader.state.db.engine.sync_engine

        def count(conn, cursor, statement, parameters, context, executemany):
            if "exchange_entries" in statement or "pg_locks" in statement:
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", count)
        try:
            results = await asyncio.gather(*(client.get(path, headers=h) for h in (v.auth, other) * 5))
            assert [r.json()["result"] for r in results] == [dict(x, replayed=True) for x in (mine, theirs)] * 5
            assert 0 < len(statements) < len(results)
            assert all("exchange_sessions" in q and "pg_locks" in q and "FOR UPDATE" not in q
                       and "exchange_entries.intent" not in q and "exchange_entries.balance" not in q
                       for q in statements)
            assert all(r.headers["Cache-Control"] == "no-store" for r in results)
            async with v.app.state.db.session_factory.begin() as db:
                await db.execute(delete(Login).where(Login.user_id == uid))
            ok, denied = await asyncio.gather(client.get(path, headers=v.auth), client.get(path, headers=other))
            assert ok.json()["result"] == dict(mine, replayed=True)
            assert denied.status_code == 401
        finally:
            event.remove(engine, "before_cursor_execute", count)


async def test_replica_streams_record_hourly_equity_only_for_connected_owners(venue):
    v = venue
    await submit(v, order())
    owner = await wallet(v)
    other_auth = await user(v.client)
    other = await wallet(v, other_auth)
    sessions = v.app.state.db.session_factory

    def point(account):
        at = account["time"]
        return (UUID(account["user"]["id"]), at // 3600, at, Decimal(account["equity"]), Decimal(account["pnl"]))

    async def account_at(frames, initial):
        async with asyncio.timeout(6):
            while True:
                event = await frames.get()
                assert event["type"] == "websocket.send"
                account = json.loads(event["text"])["account"]
                assert account["user"]["id"] == initial["user"]["id"]
                assert account["sequence"] == initial["sequence"]
                if account["time"] == v.clock():
                    return account

    expected = {point(owner), point(other)}

    async def observations():
        async with sessions() as db:
            return {(p.user_id, p.hour, p.at, p.equity, p.pnl) for p in await db.scalars(select(EquityPoint))}

    async def recorded(account):
        expected.add(point(account))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 6
        while (points := await observations()) < expected and loop.time() < deadline:
            await asyncio.sleep(.1)
        assert points == expected

    # Only the replica sockets read portfolios after setup. A primary
    # portfolio request would itself write the missing hourly observation.
    async with sibling(v) as (first, _), sibling(v) as (second, _):
        async with private_socket(first, v.auth) as left, private_socket(second, v.auth) as right:
            await asyncio.gather(account_at(left, owner), account_at(right, owner))
            v.clock.advance(3600 - NOW % 3600)
            a, b = await asyncio.gather(account_at(left, owner), account_at(right, owner))
            assert point(a) == point(b)
            assert a["equity"] != owner["equity"]
            await recorded(a)

        # Both subscriptions ended. The formerly idle account now observes
        # its first frame. Neither owner's inactive hour should be recorded.
        v.clock.advance(3600)
        async with private_socket(second, other_auth) as frames:
            await recorded(await account_at(frames, other))

    assert await observations() == expected
    async with sessions() as db:
        sequences = dict((await db.execute(select(Wallet.user_id, Wallet.sequence))).all())
        assert sequences == {UUID(account["user"]["id"]): account["sequence"] for account in (owner, other)}


async def test_core_fill_notifies_only_after_commit_without_a_synthetic_flush(venue):
    v, state = venue, venue.app.state
    uid = UUID((await wallet(v))["user"]["id"])
    payload = order()
    async with sibling(v) as (app, _), AsyncExitStack() as cleanup:
        writer, reader = state.replication, app.state.replication
        feed = app.state.exchange_feed
        old = await feed.account(uid, NOW, stream=True)
        attempts, flushes = [], []

        def observe(session, context):
            if session.info.get("stage_spot_owner") == writer.stage_spot_owner:
                flushes.append(context)

        def before_commit(session):
            if session.info.get("stage_spot_owner") != writer.stage_spot_owner or writer not in session.info:
                return
            assert session.info[writer] == {session.get_transaction(): {uid}}
            assert not writer._changed and not writer.sent
            attempts.append(session)
            if len(attempts) == 1:
                raise APIError("abort_fill", "Interrupt after Core posting", 409)

        for name, callback in (("after_flush", observe), ("before_commit", before_commit)):
            event.listen(Session, name, callback)
            cleanup.callback(event.remove, Session, name, callback)
        async with state.workspace_limits.placements:
            failed = await asyncio.create_task(submit(v, payload, status=409))
            assert failed["error"]["code"] == "abort_fill"
            assert writer not in attempts[0].info and not writer._changed
            async with state.db.session_factory() as db:
                assert (await db.get(Wallet, uid)).sequence == old["sequence"]
            assert writer.sent == reader.received == 0
            placed = await asyncio.create_task(submit(v, payload))
        assert placed["event"] == "BUY" and not placed["replayed"]
        assert len(attempts) == 2 and writer not in attempts[1].info and not flushes
        await eventually(lambda: reader.received > 0)
        assert (await feed.account(uid, NOW, stream=True))["sequence"] == placed["sequence"] == old["sequence"] + 1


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
        # A joined reservation has no separate wallet or inventory UPDATE
        # during ORM flush. It must still invalidate the read replica.
        async with state.workspace_limits.placements:
            placed = await asyncio.create_task(submit(v, order(quantity="0.02", limit_price="100")))
        assert placed["event"] == "HOLD"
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


async def test_empty_grant_group_still_checks_the_reader_lease(venue):
    from types import SimpleNamespace

    from fd_paper_trading.paper_exchange.order_reads import ReplicaReceipts

    async with sibling(venue) as (app, _):
        state = app.state
        missing = (uuid4(), uuid4(), uuid4())
        assert await state.receipts.lookup(*missing) is None
        stale = ReplicaReceipts(SimpleNamespace(db=state.db, exchange_instance=state.exchange_instance,
                                               replication=SimpleNamespace(leader=True, lease=uuid4())))
        try:
            with pytest.raises(APIError) as exc:
                await stale.lookup(*missing)
            assert exc.value.status_code == 503
        finally:
            await stale.close()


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
