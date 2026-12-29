"""Races at the writer and mobile receipt boundaries, against disposable PostgreSQL."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text

from fd_paper_trading.api.app import create_app
from fd_paper_trading.paper_exchange.models import Entry, Holding, Trade, Wallet
from fd_paper_trading.paper_exchange.service import Exchange
from test_exchange_security import api_token
from test_paper_exchange import BASE, order, submit, user, venue, wallet


@pytest.mark.parametrize("spot", [True, False], ids=["spot", "asset"])
async def test_retired_writer_cannot_commit_after_waiting_for_wallet(venue, exchange_database_url, spot):
    v = venue
    state = v.app.state
    before = await wallet(v)
    owner = UUID(before["user"]["id"])
    follower = create_app(database_url=exchange_database_url, paper_exchange=True, paper_only=True)
    old, new = state.exchange_runtime, follower.state.exchange_runtime
    retired = asyncio.Event()
    old.on_loss = retired.set
    await old.start()
    task = None
    try:
        old.scheduler.pause()
        async with state.db.session_factory() as db:
            await db.scalar(select(Wallet).where(Wallet.user_id == owner).with_for_update())
            body = order() if spot else dict(request_id=str(uuid4()), operation="deposit", amount="10")
            path = BASE + ("/orders" if spot else "/assets")
            task = asyncio.create_task(v.client.post(path, headers=v.auth, json=body))
            async with asyncio.timeout(10):
                while not await db.scalar(text("""
                    SELECT EXISTS (SELECT FROM pg_locks
                       WHERE NOT granted AND locktype='transactionid'
                         AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))
                """)):
                    assert not task.done()
                    await asyncio.sleep(.01)
            old._connection.terminate()
            await asyncio.wait_for(retired.wait(), 5)
            await asyncio.wait_for(new.wait_for_leadership(.05), 8)
            assert old.retired and not old.leader and new.leader
            await db.rollback()
            result = await asyncio.wait_for(task, 8)
            assert result.status_code == 503
            assert await db.scalar(select(Wallet.sequence).where(Wallet.user_id == owner)) == before["sequence"]
            assert not await db.scalar(select(Entry).where(Entry.request_id == UUID(body["request_id"])))
            for model in (Trade, Holding):
                assert not await db.scalar(select(model).where(model.user_id == owner))
    finally:
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await old.stop()
        await new.stop()
        await follower.state.order_reads.close()
        await follower.state.exchange_lab.close()
        follower.state.telemetry.provider.shutdown()
        await follower.state.db.engine.dispose()


async def test_resolve_before_arrival_closes_only_the_callers_id(venue):
    v = venue
    command = order()
    url = BASE + "/commands/" + command["request_id"]
    owner = (await v.client.get(url, headers=v.auth)).json()["owner_id"]
    other = await user(v.client)

    async def close(auth):
        return await v.client.post(url + "/resolve", headers=auth, json={"owner": owner})

    assert (await close(other)).status_code == 403
    assert (await close(await api_token(v, v.auth))).status_code == 403
    for _ in range(2):
        response = await close(v.auth)
        assert response.status_code == 200
        assert response.json() == dict(owner_id=owner, request_id=command["request_id"], closed=True, result=None)
        assert "no-store" in response.headers["cache-control"]
    late = await submit(v, command, status=409)
    assert late["error"]["code"] == "command_closed"
    assert (await wallet(v))["sequence"] == 1
    assert (await submit(v, command, auth=other))["event"] == "BUY"
    assert (await submit(v, order()))["event"] == "BUY"


async def test_resolve_in_flight_waits_for_committed_receipt(venue, monkeypatch):
    v = venue
    owner = (await wallet(v))["user"]["id"]
    command = order()
    path = BASE + "/commands/" + command["request_id"]
    entered, resume = asyncio.Event(), asyncio.Event()
    original = Exchange._dispatch

    async def delay(self, *args):
        row = await original(self, *args)
        entered.set()
        await resume.wait()
        return row

    monkeypatch.setattr(Exchange, "_dispatch", delay)
    task = asyncio.create_task(submit(v, command))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(4):
            assert (await v.client.get(path, headers=v.auth)).json()["result"] is None
        resolving = asyncio.create_task(v.client.post(path + "/resolve", headers=v.auth, json={"owner": owner}))
        await asyncio.sleep(.08)
        assert not resolving.done()
    finally:
        resume.set()
        original_receipt = await task
    reply = await resolving
    assert reply.status_code == 200
    assert reply.json()["result"] == dict(original_receipt, replayed=True)
    assert (await submit(v, command))["replayed"]
    async with v.app.state.db.session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(Entry).where(Entry.kind == "BUY")) == 1


@pytest.mark.parametrize("kind", ["place", "cancel", "deposit"])
async def test_database_epoch_rejects_writes_before_process_observes_loss(venue, kind):
    v = venue
    state = v.app.state
    runtime = state.exchange_runtime
    await wallet(v)
    if kind == "cancel":
        held = await submit(v, order(limit_price="100"))
    await runtime.start()
    try:
        runtime.scheduler.pause()
        async with asyncio.timeout(10):
            while runtime._active:
                await asyncio.sleep(.01)
        original = await wallet(v)
        # Model a delayed election notification. Process-local checks still
        # pass, but the database has already installed a replacement epoch.
        async with state.db.engine.begin() as conn:
            await conn.execute(text("UPDATE exchange_work.writer SET lease=:next"), {"next": uuid4()})
        assert runtime.leader and not runtime.retired
        url = BASE + "/orders"
        body = order()
        if kind == "deposit":
            url, body = BASE + "/assets", dict(request_id=str(uuid4()), operation="deposit", amount="5")
        if kind == "cancel":
            url, body = url + "/" + held["id"] + "/cancel", dict(request_id=str(uuid4()))
        response = await v.client.post(url, headers=v.auth, json=body)
        assert response.status_code == 503
        async with state.db.session_factory() as db:
            account = await db.get(Wallet, UUID(original["user"]["id"]))
            assert account.sequence == original["sequence"]
            assert not await db.scalar(select(Entry).where(Entry.request_id == UUID(body["request_id"])))
            if kind == "cancel":
                assert (await db.get(Trade, UUID(held["id"]))).status == "PENDING"
            if kind == "place":
                assert not await db.scalar(select(Trade))
    finally:
        await runtime.stop()


async def test_resolve_timeout_is_inconclusive_and_retryable(venue):
    v = venue
    owner = (await wallet(v))["user"]["id"]
    key = str(uuid4())
    path = BASE + "/commands/" + key + "/resolve"
    async with v.app.state.db.session_factory() as session:
        await session.scalar(select(Wallet).where(Wallet.user_id == UUID(owner)).with_for_update())
        failed = await v.client.post(path, json={"owner": owner}, headers=v.auth)
        assert failed.status_code == 409 and failed.json()["error"]["code"] == "command_pending"
    assert (await submit(v, order(request_id=key)))["event"] == "BUY"
    checked = await v.client.post(path, json={"owner": owner}, headers=v.auth)
    assert checked.json()["result"]["replayed"] is True


async def test_terminal_withdrawal_survives_rollback_and_reupgrade(venue):
    from sqlalchemy.exc import IntegrityError
    from fd_paper_trading.paper_exchange import migrate

    v = venue
    owner = (await wallet(v))["user"]["id"]
    key = str(uuid4())
    resolved = await v.client.post(BASE + "/commands/" + key + "/resolve", json={"owner": owner}, headers=v.auth)
    assert resolved.json()["closed"] and resolved.json()["result"] is None
    database = v.app.state.db
    async with database.engine.begin() as db:
        await migrate.rollback(db, database.exchange_source, "venue_83_appeals")
        with pytest.raises(IntegrityError, match="withdrawn command"):
            async with db.begin_nested():
                await db.execute(text("UPDATE exchange_entries SET request_id=:k WHERE user_id=:u"),
                                 dict(k=UUID(key), u=UUID(owner)))
        await migrate.migrate(db, database.exchange_source)
    assert (await submit(v, order(request_id=key), status=409))["error"]["code"] == "command_closed"
