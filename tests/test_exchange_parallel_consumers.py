"""Real PostgreSQL claims, worker shutdown and repeatable-read retries."""

import asyncio
from uuid import UUID

import pytest
from asyncpg.exceptions import SerializationError
from sqlalchemy import text

from fd_paper_trading.paper_exchange import ops_cli, work_queue
from fd_paper_trading.paper_exchange.accounting import Reconciliation
from test_paper_exchange import venue, wallet, user


async def test_parallel_consumers_keep_one_checkpoint_and_receipt_per_owner(venue, monkeypatch):
    state = venue.app.state
    state.accounting_worker = True
    await wallet(venue)
    await wallet(venue, await user(venue.client))
    assert await state.exchange_accounting.sweep() == 2
    ready = asyncio.Barrier(2)
    original = ops_cli.worker
    account = type(state.exchange_accounting)
    reconcile = account.reconcile
    seen = set()

    async def meet(self, session, owner, **kwargs):
        seen.add(owner)
        await asyncio.wait_for(ready.wait(), 10)
        return await reconcile(self, session, owner, **kwargs)

    monkeypatch.setattr(account, "reconcile", meet)
    stop = asyncio.Event()
    task = asyncio.create_task(original(state.db, state.db.exchange_source,
                                        lanes=2, stop=stop, clock=state.exchange_clock))
    try:
        async with asyncio.timeout(20):
            while not task.done():
                async with state.db.session_factory() as db:
                    count = await db.scalar(text("SELECT count(*) FROM exchange_work.audit_totals "
                                                 "WHERE processed=1 AND failed=0"))
                if count == 2:
                    break
                await asyncio.sleep(.1)
    finally:
        stop.set()
        assert await task == 0
    assert len(seen) == 2
    async with state.db.session_factory() as db:
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer")) == 0
        for owner in seen:
            assert (await db.get(Reconciliation, owner)).verified_sequence == 1


@pytest.mark.parametrize(("periodic_lag", "prefer_change"), [(5, True), (60, False)])
async def test_changed_wallet_gets_bounded_priority_over_scheduled_checks(venue, monkeypatch,
                                                                         periodic_lag, prefer_change):
    state = venue.app.state
    periodic = UUID((await wallet(venue))["user"]["id"])
    assert await state.exchange_accounting.sweep() == 1
    venue.clock.now += 60 + periodic_lag
    changed = UUID((await wallet(venue, await user(venue.client)))["user"]["id"])
    monkeypatch.setattr(work_queue, "MAX_BACKLOG", 1)
    assert await work_queue.publish(state) == 1
    async with state.db.session_factory() as db:
        selected = await db.scalar(text("SELECT dedupe_key FROM exchange_work.fd_pgqueuer"))
    assert selected == str(changed if prefer_change else periodic)


async def test_transient_conflict_replays_claim_before_recording_failure(venue, monkeypatch):
    state = venue.app.state
    state.accounting_worker = True
    uid = UUID((await wallet(venue))["user"]["id"])
    worker = state.exchange_accounting
    assert await worker.sweep() == 1
    original = worker.reconcile
    sessions = []

    async def once(db, owner):
        sessions.append(db)
        await original(db, owner)
        if len(sessions) == 1:
            raise SerializationError("concurrent writer")

    monkeypatch.setattr(worker, "reconcile", once)
    assert await work_queue.drain(state) == (1, 0)
    assert len(sessions) == 2 and sessions[0] is not sessions[1]
    async with state.db.session_factory() as db:
        assert (await db.get(Reconciliation, uid)).report["ok"]
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer")) == 0
        assert (await db.execute(text("SELECT processed,failed FROM exchange_work.audit_totals"))).one() == (1, 0)


@pytest.mark.parametrize("args", [
    ["worker", "--once", "--lanes", "2"], ["observe", "--lanes", "2"],
    ["worker", "--lanes", "0"], ["worker", "--lanes", "9"],
])
def test_concurrency_applies_only_to_persistent_workers(args, capsys):
    with pytest.raises(SystemExit):
        ops_cli.main(args)
    assert "--lanes" in capsys.readouterr().err


async def test_unclaimed_conflict_cannot_kill_worker_or_consume_receipt(venue, monkeypatch):
    state = venue.app.state
    state.accounting_worker = True
    await wallet(venue)
    assert await state.exchange_accounting.sweep() == 1
    attempts = 0
    original = work_queue.queries

    async def contended(conn):
        nonlocal attempts
        q = await original(conn)
        if attempts < 3:
            async def abort(*args):
                nonlocal attempts
                attempts += 1
                raise SerializationError("queue snapshot advanced")
            from types import SimpleNamespace
            return SimpleNamespace(dequeue=abort)
        return q

    monkeypatch.setattr(work_queue, "queries", contended)
    assert await work_queue.drain(state, defer_busy=True) == (0, 0)
    assert attempts == 3
    async with state.db.session_factory() as db:
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer")) == 1
        assert not await db.scalar(text("SELECT count(*) FROM exchange_work.audit_totals"))
    assert await work_queue.drain(state, defer_busy=True) == (1, 0)
    assert state.telemetry.registry.get_sample_value("paper_queue_conflicts_total", {"stage": "claim"}) == 3
