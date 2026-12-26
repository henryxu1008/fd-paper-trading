"""Real PostgreSQL scheduling, queue failure injection and offline migration checks."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate, observer, ops_cli, supervision, work_queue, work_store
from fd_paper_trading.paper_exchange.accounting import Reconciliation
from fd_paper_trading.paper_exchange.runtime import Runtime
from fd_paper_trading.paper_exchange.venue_control import permit
from fd_paper_trading.persistence.base import init_db
from test_exchange_runtime import settled
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet


async def recover_backlog(state):
    # The PostgreSQL test venue is shared. In particular a private stream test
    # terminates its scheduler with a batch already committed. Recover those
    # jobs through the real consumer, without deleting or rescheduling them.
    async with asyncio.timeout(75):
        while True:
            async with state.db.session_factory() as db:
                if not await db.scalar(text("SELECT EXISTS (SELECT FROM exchange_work.fd_pgqueuer)")):
                    return
            count, _ = await work_queue.drain(state)
            if not count:
                await asyncio.sleep(.25)


@pytest.fixture(autouse=True)
async def quiescent_queue(venue):
    await recover_backlog(venue.app.state)


async def enqueue(state, uid, headers=None):
    async with state.db.session_factory.begin() as db:
        q = await work_queue._store(db)
        rid, = await q.enqueue(work_store.AUDIT, uid.bytes, headers=headers, dedupe_key=str(uid), on_conflict="skip")
        return rid


async def test_published_batch_survives_producer_shutdown_and_drains_before_migration(venue):
    state = venue.app.state
    await wallet(venue)
    await wallet(venue, await user(venue.client))
    state.accounting_worker = True
    submitted = await state.exchange_accounting.sweep()
    assert 2 <= submitted <= work_queue.BATCH
    async with state.db.session_factory() as db:
        jobs = (await db.execute(text("SELECT payload FROM exchange_work.fd_pgqueuer"))).scalars().all()
        assert len(jobs) == len(set(jobs)) == submitted
    with pytest.raises(RuntimeError, match="Drain"):
        async with state.db.engine.begin() as conn:
            await migrate.rehearse(conn, state.db.exchange_source)
    await recover_backlog(state)
    async with state.db.session_factory() as db:
        for payload in jobs:
            assert await db.get(Reconciliation, UUID(bytes=payload))
    async with state.db.engine.begin() as conn:
        assert await migrate.rehearse(conn, state.db.exchange_source) == migrate.HEAD


@pytest.mark.parametrize("versioned", [True, False])
async def test_local_order_lineage_upgrades_without_guessing_history(venue, versioned):
    from fd_paper_trading.persistence.order_lineage import install_unversioned

    db = venue.app.state.db
    original, replacement = uuid4(), uuid4()
    async with db.engine.connect() as conn:
        # Shadow the shared production-shaped table only on this connection.
        # Closing it rolls the version marker and fixture back together.
        await conn.execute(text("CREATE TEMP TABLE orders (id uuid PRIMARY KEY, client_order_id text) ON COMMIT DROP"))
        await conn.execute(text("INSERT INTO orders VALUES (:id, 'old')"), {"id": original})
        if versioned:
            await migrate.migrate(conn, db.exchange_source, "venue_552_archive")
            await migrate.migrate(conn, db.exchange_source)
        else:
            await conn.run_sync(install_unversioned)
        legacy = (await conn.execute(text("SELECT id, client_order_id, replaces_order_id FROM orders"))).one()
        assert tuple(legacy) == (original, "old", None)
        await conn.execute(text("INSERT INTO orders VALUES (:id, 'new', :old)"), {"id": replacement, "old": original})
        if versioned:
            await migrate.migrate(conn, db.exchange_source, "venue_552_archive")
            await migrate.migrate(conn, db.exchange_source)
            assert await migrate.migrate(conn, db.exchange_source) == migrate.HEAD
        else:
            await conn.run_sync(install_unversioned)
        assert await conn.scalar(text("SELECT replaces_order_id FROM orders WHERE client_order_id='new'")) == original
        assert await conn.scalar(text("""
            SELECT indisunique FROM pg_index WHERE indrelid='orders'::regclass
            AND indexrelid='ix_orders_replaces_order_id'::regclass
        """))


async def test_shared_order_api_serializes_duplicate_and_competing_replacements(venue):
    """The exchange deployment also serves the general simulated orders API."""
    v = venue
    account = await v.client.post("/api/v1/accounts", headers=v.auth, json={"name": "local"})
    assert account.status_code == 201, account.text
    aid = account.json()["id"]
    orders = "/api/v1/orders"
    originals = []
    for key in ("one", "two"):
        response = await v.client.post(orders, headers=v.auth, json=dict(
            account_id=aid, symbol="AAPL", side="BUY", order_type="LIMIT",
            quantity="1", limit_price="1", client_order_id=key,
        ))
        assert response.status_code == 202 and response.json()["status"] == "OPEN"
        originals.append(response.json()["id"])

    async def amend(oid, key):
        return await v.client.patch(orders + "/" + oid, headers=v.auth,
                                    json={"limit_price": "2", "client_order_id": key})

    competing = await asyncio.gather(*(amend(oid, "shared") for oid in originals))
    assert sorted(r.status_code for r in competing) == [200, 409]
    winner, = (r.json() for r in competing if r.status_code == 200)
    loser, = (oid for oid, r in zip(originals, competing) if r.status_code == 409)
    unchanged = await v.client.get(orders + "/" + loser, headers=v.auth)
    assert unchanged.json()["status"] == "OPEN"
    same = await asyncio.gather(amend(loser, "retry"), amend(loser, "retry"))
    assert all(r.status_code == 200 for r in same)
    assert same[0].json() == same[1].json() and same[0].json()["replaces_order_id"] == loser
    book = await v.client.get(f"/api/v1/accounts/{aid}/orders", headers=v.auth)
    assert len(book.json()) == 4
    assert {r["id"] for r in book.json() if r["status"] == "OPEN"} == {winner["id"], same[0].json()["id"]}


async def test_concurrent_boot_venue_revisions_rollback_and_guards(venue):
    state = venue.app.state
    db = state.db
    uid = UUID((await wallet(venue))["user"]["id"])
    await asyncio.gather(init_db(db), init_db(db))
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        with pytest.raises(ValueError):
            await migrate.migrate(conn, "public", migrate.BASE)
        assert await migrate.rehearse(conn, db.exchange_source) == migrate.HEAD
        queue = await work_store.queries(conn)
        await queue.verify_schema()
        assert await conn.scalar(text("SELECT relpersistence='p' FROM pg_class WHERE "
                                      "oid='exchange_work.fd_pgqueuer'::regclass"))
    await enqueue(state, uid)
    with pytest.raises(RuntimeError, match="Drain"):
        async with db.engine.begin() as conn:
            await migrate.migrate(conn, db.exchange_source, migrate.BASE)
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        assert await conn.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer")) == 1
    assert (await work_queue.drain(state)) == (1, 0)
    async with db.engine.begin() as conn:
        assert await migrate.migrate(conn, db.exchange_source, migrate.BASE) == migrate.BASE
    await init_db(db)
    assert UUID((await wallet(venue))["user"]["id"]) == uid


async def test_job_crash_rolls_back_claim_and_checkpoint_then_only_one_worker_commits(venue, monkeypatch):
    state = venue.app.state
    uid = UUID((await wallet(venue))["user"]["id"])
    await command(venue, "/assets", operation="deposit", amount="200")
    assert sum(k is not None for k in await asyncio.gather(*(enqueue(state, uid) for _ in range(6)))) == 1
    worker = state.exchange_accounting
    original = worker.reconcile
    entered = asyncio.Event()

    async def disconnect_after_flush(*args):
        await original(*args)
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "reconcile", disconnect_after_flush)
    first = asyncio.create_task(work_queue.consume(state, uuid4()))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert await asyncio.wait_for(work_queue.consume(state, uuid4()), 5) is None
        async with state.db.session_factory() as db:
            assert not await db.get(Reconciliation, uid)
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
    async with state.db.session_factory() as db:
        assert not await db.get(Reconciliation, uid)
        assert (await supervision.summary(db))["depth"] == 1
    monkeypatch.setattr(worker, "reconcile", original)
    results = await asyncio.gather(*(work_queue.consume(state, uuid4()) for _ in range(4)))
    assert [item["failed"] for item in results if item] == [False]
    async with state.db.session_factory() as db:
        record = await db.get(Reconciliation, uid)
        assert record.report["ok"] and record.sequence == 2  # initial funding and deposit
        assert (await supervision.summary(db))["depth"] == 0


async def test_worker_retry_is_redacted_linked_to_producer_and_persists_on_restart(venue, monkeypatch, caplog):
    state = venue.app.state
    state.accounting_worker = True
    uid = UUID((await wallet(venue))["user"]["id"])
    await command(venue, "/assets", operation="deposit", amount="250")
    worker = state.exchange_accounting
    # Scope the fixture to this one wallet even when the shared test store
    # already contains earlier, independently due accounts.
    with state.telemetry.operation("queue.publish"):
        headers = {}
        work_queue._CARRIER.inject(headers)
        rid = await enqueue(state, uid, headers)
    parent = state.telemetry.recent.rows[0]
    with monkeypatch.context() as patch:
        patch.setattr(worker, "reconcile", AsyncMock(side_effect=RuntimeError("private queue failure")))
        assert await work_queue.drain(state) == (1, 1)
        assert await work_queue.drain(state) == (0, 0)
    async with state.db.session_factory.begin() as db:
        assert not await db.get(Reconciliation, uid)
        assert "worker" in (await supervision.summary(db))["alerts"]
        report = await supervision.latest_trace(db)
        assert (report["trace"], report["parent"], report["result"]) == (parent["trace"], parent["id"], "error")
        assert not await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer_log "
                                        "WHERE job_id=:rid AND traceback IS NOT NULL"), {"rid": rid})
        await db.execute(text("UPDATE exchange_work.fd_pgqueuer SET execute_after=now() WHERE id=:rid"), {"rid": rid})
    assert await ops_cli.worker(state.db, state.db.exchange_source, once=True) == 0
    async with state.db.session_factory() as db:
        result = await supervision.latest_trace(db)
        assert result["result"] == "ok" and result["trace"] == parent["trace"]
        assert "worker" not in (await supervision.summary(db))["alerts"]
        assert (await db.get(Reconciliation, uid)).report["ok"]
        data = json.dumps([result, await supervision.summary(db), report, list(state.telemetry.recent.rows)])
        assert str(uid) not in data and "private queue failure" not in data + caplog.text


async def test_standby_cannot_schedule_before_lock_and_retired_leader_cannot_return(venue, monkeypatch):
    state = venue.app.state
    first = state.exchange_runtime
    second = Runtime(venue.app)
    retired = asyncio.Event()
    first.on_loss = retired.set
    await submit(venue, order(quantity="0.03", limit_price="200000", twap_slices=3, twap_interval=4))
    owner = UUID((await wallet(venue))["user"]["id"])
    # Keep both scheduled jobs scoped to this fixture. A full batch of
    # unrelated wallet audits in the shared database can outlast failover.
    async def publish_owner(state):
        return int(await enqueue(state, owner) is not None)

    monkeypatch.setattr(work_queue, "publish", publish_owner)
    monkeypatch.setattr(state.exchange_sweeper, "_pending", AsyncMock(return_value=({owner}, set(), set(), set())))
    await first.start()
    follower = asyncio.create_task(second.wait_for_leadership(.05))
    try:
        await settled(first)
        first.scheduler.pause()
        await asyncio.sleep(.12)
        assert not second.leader and not follower.done()
        with pytest.raises(RuntimeError, match="Stop the active venue"):
            async with state.db.engine.begin() as conn:
                await migrate.rehearse(conn, state.db.exchange_source)
        active = first.lease
        account = SimpleNamespace(owner=owner, binding="test", id="test", key_id=lambda **_: "test",
                                  max_order=1, max_daily=1, max_leverage=1, allow_auto=False,
                                  allow_swap=False, private_stream=False)
        before = permit(state, account)
        venue.clock.now += 4
        first._connection.terminate()
        await asyncio.wait_for(retired.wait(), 5)
        await asyncio.wait_for(follower, 5)
        assert second.lease != active and second.leader and not first.leader
        assert (await venue.client.get(BASE + "/markets")).status_code == 503
        await first.run("settlement")
        assert not first.leader
        await second.start()
        await settled(second)
        second.scheduler.pause()
        for runtime in (first, second):
            audit = runtime.cycles["accounting"]
            assert audit.processed == 1 and not audit.failures
        monkeypatch.setattr(state, "exchange_runtime", second)
        assert permit(state, account) != before
        rows = (await wallet(venue))["history"]["entries"]
        assert sorted(r["time"] for r in rows if r["kind"] == "BUY") == [NOW, NOW + 4]
        assert "scheduler" not in (await observer.poll(state.db, state.db.exchange_source))["alerts"]
    finally:
        follower.cancel()
        await asyncio.gather(follower, return_exceptions=True)
        await first.stop()
        await second.stop()
    assert "scheduler" in (await observer.poll(state.db, state.db.exchange_source))["alerts"]


async def test_watchdog_works_without_api_and_reports_no_sensitive_fields(venue, capsys):
    db = venue.app.state.db
    assert await observer.watch(db, db.exchange_source, once=True) == 2
    assert "scheduler" in json.loads(capsys.readouterr().out)["alerts"]
    assert await observer.poll(db, "public") == {"alerts": ["database"]}
    def broken():
        raise RuntimeError("postgres://private-host:password")
    unavailable = SimpleNamespace(session_factory=SimpleNamespace(begin=broken))
    assert await observer.watch(unavailable, "public", once=True) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["alerts"] == ["database"] and "private" not in str(report)
