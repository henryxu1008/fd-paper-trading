"""DB-level cost and correctness checks for the scheduler and owner projection."""
from uuid import UUID

from sqlalchemy import event, text

from fd_paper_trading.paper_exchange import migrate, supervision, work_queue
from test_paper_exchange import BASE, DAY, NOW, order, submit, venue, wallet


async def test_retention_catches_up_in_bounded_transactions_without_heartbeat(venue, monkeypatch):
    state = venue.app.state
    await wallet(venue)
    assert await state.exchange_accounting.sweep() == 1
    async with state.db.session_factory.begin() as db:
        assert (await db.execute(text("SELECT count(*) FROM exchange_work.fd_pgqueuer_log"))).scalar_one() == 3
        await db.execute(text("""
            INSERT INTO exchange_work.fd_pgqueuer_log (created, job_id, status, entrypoint, priority)
            SELECT now() - interval '8 days', n, 'successful', 'wallet_reconcile', 0
            FROM generate_series(1, 5001) n
        """))
    monkeypatch.setattr(supervision, "PRUNE_BATCHES", 2)
    monkeypatch.setattr(supervision, "PRUNE_SECONDS", 60)
    runtime = state.exchange_runtime
    assert "queue_retention" in runtime.cycles
    assert await runtime._invoke("queue_retention", NOW) == (4000, 0)
    assert state.telemetry.log_age._value.get() >= 8 * DAY
    assert await runtime._invoke("queue_retention", NOW) == (1001, 0)
    assert state.telemetry.log_age._value.get() < DAY
    async with state.db.session_factory() as db:
        assert await db.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer_log")) == 3


async def test_two_midnight_refreshes_fit_under_lag_with_fast_consumers(venue):
    """Isolate producer capacity. Consumers finish a page between refill ticks."""
    state = venue.app.state
    state.accounting_worker = True
    midnight = NOW - NOW % DAY + DAY
    async with state.db.session_factory.begin() as db:
        await db.execute(text("""
            WITH people AS (
                INSERT INTO users(id,email,password_hash,is_active,is_admin,created_at)
                SELECT gen_random_uuid(), n::text || '@fixture.invalid', 'fixture', true, false, now()
                FROM generate_series(1,4096) n RETURNING id
            ), wallets AS (
                INSERT INTO exchange_wallets(user_id,available,sequence)
                SELECT id,10000,1 FROM people RETURNING user_id
            )
            INSERT INTO exchange_reconciliations(user_id,sequence,checked_at,full_at,verified_sequence,verified_at,report)
            SELECT user_id,1,:prev,:prev,1,:prev,'{}'::jsonb FROM wallets
        """), {"prev": midnight - 30})
    runtime = state.exchange_runtime
    for start in (midnight, midnight + 60):
        total = 0
        for offset in range(0, 60, runtime.cycles["accounting"].interval):
            venue.clock.now = start + offset
            count = await state.exchange_accounting.sweep()
            assert 0 < count <= work_queue.MAX_BACKLOG
            if count >= work_queue.MAX_BACKLOG // 2:
                assert await state.exchange_accounting.sweep() == 0
            async with state.db.session_factory.begin() as db:
                done = await db.execute(text("""
                    WITH completed AS (DELETE FROM exchange_work.fd_pgqueuer RETURNING dedupe_key)
                    UPDATE exchange_reconciliations SET checked_at=:now
                    WHERE user_id IN (SELECT dedupe_key::uuid FROM completed)
                """), {"now": venue.clock.now})
                assert done.rowcount == count
            total += count
            if total == 4096:
                break
        assert total == 4096


async def test_inbox_projection_bulk_reads_quiet_changes_and_cold_rollback(venue):
    v = venue
    state = v.app.state
    uid = UUID((await wallet(v))["user"]["id"])
    feed = state.exchange_feed
    async with state.db.session_factory.begin() as db:
        await db.execute(text("""
            INSERT INTO exchange_messages(user_id,kind,category,occurred_at,detail)
            SELECT :uid, 'LIQUIDATION_RISK', 'risk', :ts, '{"symbol":"BTCUSDT"}'::jsonb
            FROM generate_series(1,10000)
        """), {"uid": uid, "ts": NOW})
    original = (await feed.account(uid, NOW))["inbox"]
    assert original["unread"] == 10000 and original["arrival"]
    assert original["generation"] > 0
    assert (await wallet(v))["inbox"]["generation"] == original["generation"]
    statements = []

    def trace(conn, cursor, statement, *args):
        statements.append(statement)

    engine = state.db.engine.sync_engine
    event.listen(engine, "before_cursor_execute", trace)
    try:
        assert (await feed.account(uid, NOW + 1))["inbox"] == original
        assert len(statements) == 2
        assert not any("exchange_messages" in stmt for stmt in statements)
    finally:
        event.remove(engine, "before_cursor_execute", trace)

    minute = NOW // 60 % 1440
    pref = dict(owner=str(uid), revision=0, categories=["risk"], quiet_start=minute + 1, quiet_end=minute + 2)
    (await v.client.put(BASE + "/messages/preferences", headers=v.auth, json=pref)).raise_for_status()
    assert (await feed.account(uid, NOW + 2))["inbox"]["preferences"]["revision"] == 1
    assert not (await feed.account(uid, NOW + 60))["inbox"]["arrival"]
    assert (await feed.account(uid, NOW + 120))["inbox"]["arrival"] == original["arrival"]
    async with state.db.session_factory() as db:
        await db.execute(text("DELETE FROM exchange_messages"))
        assert await db.scalar(text("SELECT unread FROM exchange_inbox_state")) == 0
        await db.rollback()
    last = original["latest_id"]
    generation = original["generation"]
    for i, params in enumerate(({"id": last}, {"through": last})):
        marked = await v.client.post(BASE + "/messages/read", json=params, headers=v.auth)
        marked.raise_for_status()
        result = (await feed.account(uid, NOW + 121 + i))["inbox"]
        assert result["generation"] == marked.json()["generation"] > generation
        generation = result["generation"]
        assert (await wallet(v))["inbox"]["generation"] == generation
        assert result["unread"] == (9999 if not i else 0)
        assert result["latest_id"] == last

    await submit(v, order())
    async with state.db.engine.begin() as db:
        await migrate.rollback(db, state.db.exchange_source, "venue_70_spaces")
        assert not await db.scalar(text("SELECT to_regclass('exchange_inbox_state')"))
        await migrate.migrate(db, state.db.exchange_source)
        assert await db.scalar(text("SELECT unread FROM exchange_inbox_state")) == 1
