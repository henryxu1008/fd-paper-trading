"""PgQueuer page boundaries, replay integrity and cold-account refresh costs."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, insert, select, text, update

from fd_paper_trading.paper_exchange import accounting, supervision, work_queue
from fd_paper_trading.paper_exchange.accounting import Reconciliation, Statement
from fd_paper_trading.paper_exchange.catalogue import GRANT
from fd_paper_trading.paper_exchange.models import Entry, Wallet
from fd_paper_trading.persistence.models import User
from test_paper_exchange import DAY, NOW, order, submit, venue, wallet


async def _wallets(state, n=work_queue.BATCH):
    state.accounting_worker = True
    owners = [uuid4() for _ in range(n)]
    async with state.db.session_factory.begin() as db:
        await db.execute(insert(User), [
            dict(id=uid, email=f"{uid.hex}@example.invalid", password_hash="fixture") for uid in owners])
        await db.execute(insert(Wallet), [
            dict(user_id=uid, available=GRANT, sequence=1) for uid in owners])
        await db.execute(insert(Entry), [
            dict(user_id=uid, sequence=1, amount=GRANT, balance=GRANT, occurred_at=NOW,
                 kind="GRANT", detail={"booked_at": NOW}) for uid in owners])
    return owners


async def test_periodic_and_full_pages_keep_per_wallet_receipts_and_bounded_reads(venue):
    state = venue.app.state
    owners = await _wallets(state)
    statements = []

    def trace(_conn, _cursor, sql, *args):
        statements.append(sql)

    engine = state.db.engine.sync_engine
    for instant in (NOW, NOW + 60, NOW + DAY):
        venue.clock.now = instant
        assert await state.exchange_accounting.sweep() == len(owners)
        statements.clear()
        event.listen(engine, "before_cursor_execute", trace)
        try:
            assert await work_queue.drain(state, defer_busy=True) == (len(owners), 0)
        finally:
            event.remove(engine, "before_cursor_execute", trace)
        reads = [sql for sql in statements if sql.startswith("SELECT")]
        assert sum("FROM exchange_entries" in sql for sql in reads) == 1
        assert sum("FROM exchange_statements" in sql for sql in reads) == 1
        spans = state.telemetry.recent.rows
        assert spans[0]["operation"] == "queue.batch" and spans[0]["result"] == "ok"
        linked = list(spans)[1:len(owners) + 1]
        assert all(row["operation"] == "queue.reconcile" and row["parent"] for row in linked)
        assert len({row["id"] for row in linked}) == len(owners)
        async with state.db.session_factory() as db:
            rows = (await db.scalars(select(Reconciliation))).all()
            assert {row.user_id for row in rows} == set(owners)
            for row in rows:
                assert row.checked_at == row.verified_at == instant and row.report["ok"]
                assert row.full_at == (NOW if instant < NOW + DAY else instant)
            assert len((await db.scalars(select(Statement))).all()) == len(owners)
    async with state.db.session_factory() as db:
        summary = await supervision.summary(db)
        assert (summary["depth"], summary["processed"], summary["failed"]) == (0, 3 * len(owners), 0)
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer_log "
                                    "WHERE status='successful'")) == 3 * len(owners)


async def test_producer_avoids_query_compilation_without_changing_queue_or_pool(venue):
    state = venue.app.state
    owners = await _wallets(state)
    queries = []

    def trace(_conn, _cursor, sql, *args):
        queries.append(sql)

    engine = state.db.engine.sync_engine
    event.listen(engine, "before_cursor_execute", trace)
    try:
        assert await work_queue.publish(state) == len(owners)
        assert await work_queue.publish(state) == 0
    finally:
        event.remove(engine, "before_cursor_execute", trace)
    assert queries.count("SET LOCAL jit = off") == 2
    assert sum("FROM exchange_work.wallet_schedule" in sql for sql in queries) == 2
    async with state.db.session_factory() as db:
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer")) == len(owners)
    async with state.db.engine.connect() as db:
        async with db.begin():
            assert await db.scalar(text("SELECT context FROM pg_settings WHERE name='jit'")) == "user"
            default = await db.scalar(text("SHOW jit"))
        async with db.begin():
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await supervision.summary(db)
            assert await db.scalar(text("SHOW jit")) == "off"
        assert await db.scalar(text("SHOW jit")) == default


async def test_mixed_page_replays_active_inventory_and_detects_unrecorded_cash(venue):
    state = venue.app.state
    owners = await _wallets(state, work_queue.BATCH - 1)
    await submit(venue, order(limit_price="100", quantity="0.02"))
    active = UUID((await wallet(venue))["user"]["id"])
    async with state.db.session_factory.begin() as db:
        await db.execute(update(Wallet).where(Wallet.user_id == owners[0]).values(available=GRANT - 1))
    async with state.db.session_factory() as db:
        assert set(await state.exchange_accounting.prefetch(db, owners + [active])) == set(owners)
    assert await state.exchange_accounting.sweep() == work_queue.BATCH
    assert await work_queue.drain(state, defer_busy=True) == (work_queue.BATCH, 0)
    async with state.db.session_factory() as db:
        for row in await db.scalars(select(Reconciliation)):
            assert row.report["ok"] == (row.user_id != owners[0])
            assert row.verified_sequence == (row.sequence if row.report["ok"] else 0)
            if row.user_id == active:
                assert len(row.report["snapshot"]["orders"]) == 1
            audit = await accounting.inspect_wallet(db, await db.get(Wallet, row.user_id))
            assert audit == {key: value for key, value in row.report.items() if key != "settlement"}


async def test_bad_wallet_rolls_back_the_page_and_retries_only_that_receipt(venue, monkeypatch, caplog):
    state = venue.app.state
    owners = await _wallets(state)
    worker = state.exchange_accounting
    assert await worker.sweep() == len(owners)
    original = worker.reconcile

    async def reject(session, owner, **kwargs):
        await original(session, owner, **kwargs)
        if owner == owners[-1]:
            raise RuntimeError("sensitive fixture")

    with monkeypatch.context() as patch:
        patch.setattr(worker, "reconcile", reject)
        assert await work_queue.drain(state, defer_busy=True) == (len(owners), 1)
    assert "retrying individual jobs" in caplog.text and "sensitive fixture" not in caplog.text
    async with state.db.session_factory.begin() as db:
        assert await db.get(Reconciliation, owners[-1]) is None
        assert set(await db.scalars(select(Statement.user_id))) == set(owners[:-1])
        summary = await supervision.summary(db)
        assert (summary["depth"], summary["processed"], summary["failed"]) == (1, len(owners), 1)
        await db.execute(text("UPDATE exchange_work.fd_pgqueuer SET execute_after=now()"))
    assert await work_queue.drain(state, defer_busy=True) == (1, 0)


async def test_interrupted_page_restores_every_claim_checkpoint_and_counter(venue, monkeypatch):
    state = venue.app.state
    owners = await _wallets(state)
    assert await state.exchange_accounting.sweep() == len(owners)
    acknowledged, hold = asyncio.Event(), asyncio.Event()
    record = supervision.record_attempt

    async def interrupt(*args, **kwargs):
        await record(*args, **kwargs)
        acknowledged.set()
        await hold.wait()

    with monkeypatch.context() as patch:
        patch.setattr(supervision, "record_attempt", interrupt)
        task = asyncio.create_task(work_queue.drain(state, defer_busy=True))
        try:
            await asyncio.wait_for(acknowledged.wait(), 10)
            assert await work_queue.consume(state, uuid4()) is None
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    async with state.db.session_factory() as db:
        summary = await supervision.summary(db)
        assert (summary["depth"], summary["processed"], summary["failed"]) == (len(owners), 0, 0)
        assert await db.scalar(select(Reconciliation)) is None
        assert await db.scalar(select(Statement)) is None
    assert await work_queue.drain(state, defer_busy=True) == (len(owners), 0)


async def test_overflow_cannot_silently_truncate_journal(venue, monkeypatch):
    state = venue.app.state
    owners = await _wallets(state)
    monkeypatch.setattr(accounting, "_PAGE_ROWS", len(owners))
    async with state.db.session_factory.begin() as db:
        db.add(Entry(user_id=owners[-1], sequence=3, amount=0, balance=GRANT, occurred_at=NOW,
                     kind="GRANT", detail={"booked_at": NOW}))
        await db.flush()
        assert not await state.exchange_accounting.prefetch(db, owners)
    assert await state.exchange_accounting.sweep() == len(owners)
    assert await work_queue.drain(state, defer_busy=True) == (len(owners), 0)
    async with state.db.session_factory() as db:
        broken = await db.get(Reconciliation, owners[-1])
        assert not broken.report["ok"] and broken.verified_sequence == 0


async def test_page_timeout_reclaims_singly_without_charging_the_wallets(venue, monkeypatch, caplog):
    state = venue.app.state
    owners = await _wallets(state)
    assert await state.exchange_accounting.sweep() == len(owners)
    stalled = asyncio.Event()

    async def block(*args):
        await stalled.wait()

    monkeypatch.setattr(work_queue, "PAGE_SECONDS", .25)
    monkeypatch.setattr(state.exchange_accounting, "prefetch", block)
    async with asyncio.timeout(20):
        assert await work_queue.drain(state, defer_busy=True) == (len(owners), 0)
    assert "rolled back (timeout)" in caplog.text
    async with state.db.session_factory() as db:
        assert set(await db.scalars(select(Statement.user_id))) == set(owners)
        summary = await supervision.summary(db)
        assert (summary["depth"], summary["processed"], summary["failed"]) == (0, len(owners), 0)
