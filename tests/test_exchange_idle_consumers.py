"""One cheap idle poll per multi-lane worker, with real PostgreSQL receipts."""
import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import ops_cli, supervision, work_queue
from fd_paper_trading.paper_exchange.accounting import Accounting, Reconciliation
from test_paper_exchange import venue, wallet


async def test_parked_lanes_share_one_probe_then_wake_for_work(venue, monkeypatch):
    state = venue.app.state
    state.accounting_worker = True
    uid = UUID((await wallet(venue))["user"]["id"])
    probes, pulses, drains = [], [], []
    idle, complete, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    probe, pulse, drain = work_queue.has_work, supervision.worker_pulse, work_queue.drain

    async def observe(guard):
        probes.append(guard)
        return await probe(guard)

    async def heartbeat(*args):
        await pulse(*args)
        pulses.append(args[2])
        if len(pulses) == 2:
            idle.set()
        if args[2]:
            complete.set()

    async def run(*args, **kwargs):
        drains.append(args[1])
        return await drain(*args, **kwargs)

    monkeypatch.setattr(work_queue, "has_work", observe)
    monkeypatch.setattr(supervision, "worker_pulse", heartbeat)
    monkeypatch.setattr(work_queue, "drain", run)
    task = asyncio.create_task(ops_cli.worker(state.db, state.db.exchange_source,
                                              lanes=4, stop=stop, clock=state.exchange_clock))
    try:
        async with asyncio.timeout(10):
            await idle.wait()
            assert pulses == [0, 0] and len(probes) == 2 and len(set(probes)) == 1
            assert not drains
            assert await state.exchange_accounting.sweep() == 1
            await complete.wait()
    finally:
        stop.set()
        assert await asyncio.wait_for(task, 5) == 0
    assert len(set(drains)) == 4
    async with state.db.session_factory() as db:
        assert (await db.get(Reconciliation, uid)).verified_sequence == 1
        assert (await db.execute(text("SELECT sum(processed), sum(failed) FROM exchange_work.audit_totals"))).one() == (1, 0)
        assert (await supervision.latest_trace(db))["result"] == "ok"
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.worker_instances")) == 1


async def test_failed_guard_cancels_parked_lanes(venue, monkeypatch):
    state = venue.app.state

    async def disconnect(guard):
        await guard.invalidate()
        raise ConnectionError("probe disconnected")

    monkeypatch.setattr(work_queue, "has_work", disconnect)
    async with asyncio.timeout(5):
        with pytest.raises(ExceptionGroup) as error:
            await ops_cli.worker(state.db, state.db.exchange_source, lanes=4, clock=state.exchange_clock)
    assert error.value.subgroup(ConnectionError)


async def test_competing_groups_preserve_failed_receipt_and_later_retry(venue, monkeypatch):
    state = venue.app.state
    state.accounting_worker = True
    uid = UUID((await wallet(venue))["user"]["id"])
    assert await state.exchange_accounting.sweep() == 1
    stop, failed = asyncio.Event(), asyncio.Event()
    pulse = supervision.worker_pulse

    async def reject(*args, **kwargs):
        raise RuntimeError("fixture")

    async def observe(*args):
        await pulse(*args)
        if args[3]:
            failed.set()

    with monkeypatch.context() as patch:
        patch.setattr(Accounting, "reconcile", reject)
        patch.setattr(supervision, "worker_pulse", observe)
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            for _ in range(2):
                group.create_task(ops_cli.worker(state.db, state.db.exchange_source, lanes=2,
                                                 stop=stop, clock=state.exchange_clock))
            await failed.wait()
            stop.set()
    async with state.db.session_factory.begin() as db:
        assert await db.get(Reconciliation, uid) is None
        summary = await supervision.summary(db)
        assert (summary["processed"], summary["failed"], summary["depth"]) == (1, 1, 1)
        assert (await supervision.latest_trace(db))["result"] == "error"
        await db.execute(text("UPDATE exchange_work.fd_pgqueuer SET execute_after=now()"))
    assert await work_queue.drain(state) == (1, 0)
    async with state.db.session_factory() as db:
        assert (await db.get(Reconciliation, uid)).verified_sequence == 1
        summary = await supervision.summary(db)
        assert (summary["processed"], summary["failed"], summary["depth"]) == (2, 1, 0)


@pytest.mark.parametrize("once", [True, False])
async def test_single_lane_keeps_its_own_poll_and_first_batch(venue, once, monkeypatch):
    state = venue.app.state
    state.accounting_worker = True
    await wallet(venue)
    assert await state.exchange_accounting.sweep() == 1
    stop = asyncio.Event()
    drain = work_queue.drain

    async def unexpected(*args):
        pytest.fail("single lane must not wait on the multi-lane supervisor")

    async def first(*args, **kwargs):
        result = await drain(*args, **kwargs)
        assert result == (1, 0)
        stop.set()
        return result

    monkeypatch.setattr(work_queue, "has_work", unexpected)
    monkeypatch.setattr(work_queue, "drain", first)
    async with asyncio.timeout(5):
        assert await ops_cli.worker(state.db, state.db.exchange_source, once=once,
                                    stop=stop, clock=state.exchange_clock) == 0
