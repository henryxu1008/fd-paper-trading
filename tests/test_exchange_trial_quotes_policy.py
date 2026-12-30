"""Cutover checks use real transactions on fresh, disposable PostgreSQL only."""
import asyncio
from contextlib import asynccontextmanager

import asyncpg
import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate
from fd_paper_trading.paper_exchange.trial_policy import ensure_trial_quotes, trial_quote_blockers
from fd_paper_trading.paper_exchange.work_store import LEADER
from fd_paper_trading.persistence.base import init_db
from test_exchange_trial_schema import database


@asynccontextmanager
async def connection(db):
    url = db.engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    conn = await asyncpg.connect(url, command_timeout=5)
    try:
        yield conn
    finally:
        await conn.close()


async def seed(conn):
    uid = await conn.fetchval("""
        INSERT INTO users(id, email, password_hash, is_active, is_admin, created_at)
        VALUES (gen_random_uuid(), 'offline@example.invalid', '!', false, false, now()) RETURNING id
    """)
    await conn.execute("INSERT INTO exchange_wallets(user_id, available, sequence) VALUES($1, 900, 7)", uid)
    return uid


async def test_upgrade_retains_paper_execution_and_requires_an_explicit_cutover(database, monkeypatch):
    await init_db(database)
    async with connection(database) as conn:
        with pytest.raises(RuntimeError, match="isolated simulated trial"):
            async with conn.transaction():
                await ensure_trial_quotes(conn, True)
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE exchange_venue SET trial_live_quotes = true")
    # Recreate V9.3 without the additive flag. Its preflight must be usable
    # before deploying a new schema, without disclosing owners or symbols.
    async with database.engine.begin() as db:
        await migrate.rollback(db, database.exchange_source, "venue_93_public")
        await db.execute(text("ALTER TABLE exchange_venue DROP COLUMN trial_live_quotes"))
        await db.execute(text("UPDATE exchange_venue SET trial_mode=true"))
    async with connection(database) as conn:
        owner = await seed(conn)
        await conn.execute("""
            INSERT INTO exchange_holdings(user_id,symbol,quantity,locked,cost_basis,avg_price,realized_pnl)
            VALUES ($1,'DELISTED',0,0,0,0,100)
        """, owner)
        async with conn.transaction(readonly=True):
            assert not any((await trial_quote_blockers(conn)).values())
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await init_db(database)
    async with connection(database) as conn:
        with pytest.raises(RuntimeError, match="transaction"):
            await ensure_trial_quotes(conn, True)
        async with conn.transaction():
            await ensure_trial_quotes(conn, False)
        assert await conn.fetchval("SELECT NOT trial_live_quotes FROM exchange_venue")
        await conn.execute("SELECT pg_advisory_lock($1)", LEADER)
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            async with conn.transaction(isolation="repeatable_read"):
                await ensure_trial_quotes(conn, True)
        with pytest.raises(RuntimeError, match="failed lease"):
            async with conn.transaction():
                await ensure_trial_quotes(conn, True)
                raise RuntimeError("failed lease")
        assert await conn.fetchval("SELECT NOT trial_live_quotes FROM exchange_venue")
        async with conn.transaction():
            await ensure_trial_quotes(conn, True)
        assert await conn.fetchval("SELECT trial_live_quotes AND trial_mode AND source='local_synthetic' "
                                   "FROM exchange_venue")
        assert await conn.fetchval("SELECT available=900 AND sequence=7 FROM exchange_wallets WHERE user_id=$1", owner)
        assert await conn.fetchval("SELECT realized_pnl=100 FROM exchange_holdings WHERE user_id=$1", owner)
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE exchange_venue SET source='public'")
        # Normal business after cutover cannot prevent a same-mode restart.
        await conn.execute("UPDATE exchange_holdings SET quantity=2 WHERE user_id=$1", owner)
    await init_db(database)
    async with connection(database) as conn:
        async with conn.transaction():
            await ensure_trial_quotes(conn, True)
        with pytest.raises(RuntimeError, match="cannot revert"):
            async with conn.transaction():
                await ensure_trial_quotes(conn, False)
        assert await conn.fetchval("SELECT trial_live_quotes FROM exchange_venue")
    async with database.engine.begin() as db:
        with pytest.raises(RuntimeError, match="cannot roll back"):
            await migrate.rollback(db, database.exchange_source, "venue_93_public")
        with pytest.raises(RuntimeError, match="cannot roll back"):
            await db.run_sync(migrate._run, "venue_93_public", True)
        assert await migrate.current(db) == migrate.HEAD


async def test_existing_public_feed_upgrade_preserves_orders_and_starts_without_channel_consent(database, monkeypatch):
    await init_db(database)
    async with database.engine.begin() as db:
        # Reconstruct the prior schema in the disposable, non-trial database.
        await migrate.rollback(db, database.exchange_source, "venue_94_quotes")
        await db.execute(text("DROP TABLE exchange_fill_channels"))
        await db.execute(text("UPDATE exchange_venue SET trial_mode=true, trial_live_quotes=true"))

    async with connection(database) as conn:
        owner = await seed(conn)
        original = await conn.fetchval("""
            INSERT INTO exchange_trades(id,user_id,symbol,product,side,status,quantity,collateral,fee,
                                        created_at,checked_at,limit_price)
            VALUES (gen_random_uuid(),$1,'BTCUSDT','spot','BUY','PENDING',0.01,100,0,1,1,9990) RETURNING id
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_entries(user_id,sequence,trade_id,kind,amount,balance,occurred_at)
            VALUES($1,7,$2,'HOLD',-100,900,1)
        """, owner, original)
        await conn.execute("""
            INSERT INTO exchange_holdings(user_id,symbol,quantity,locked,cost_basis,avg_price,realized_pnl)
            VALUES ($1,'ETHUSDT',1,0,100,100,0)
        """, owner)
        identity = await conn.fetchval("SELECT workspace_id FROM exchange_venue")
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await asyncio.gather(init_db(database), init_db(database))
    async with connection(database) as conn:
        async with conn.transaction():
            await ensure_trial_quotes(conn, True)
        assert await conn.fetchval("SELECT version_num FROM exchange_schema_version") == "venue_102_channels"
        assert await conn.fetchval("SELECT workspace_id FROM exchange_venue WHERE trial_mode AND trial_live_quotes") == identity
        assert await conn.fetchval("SELECT count(*) FROM exchange_fill_channels") == 0
        assert await conn.fetchval("""
            SELECT w.sequence=7 AND w.available=e.balance AND e.balance=900 AND e.kind='HOLD'
                   AND t.status='PENDING' AND h.quantity=1
              FROM exchange_wallets w JOIN exchange_entries e USING(user_id)
              JOIN exchange_holdings h USING(user_id) JOIN exchange_trades t ON e.trade_id=t.id
             WHERE w.user_id=$1 AND t.id=$2
        """, owner, original)


async def test_quote_preflight_counts_all_symbols_and_preserves_outstanding_records(database, monkeypatch):
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await init_db(database)
    async with connection(database) as conn:
        owner = await seed(conn)
        await conn.execute("""
            INSERT INTO exchange_trades(id,user_id,symbol,product,side,status,quantity,collateral,fee,
                                        created_at,checked_at,leverage,expires_at)
            VALUES (gen_random_uuid(),$1,'FORMER','spot','BUY','PENDING',1,1,0,1,1,NULL,NULL),
                   (gen_random_uuid(),$1,'ETHUSDT','futures','SHORT','ACTIVE',1,1,0,1,1,2,NULL),
                   (gen_random_uuid(),$1,'FOREX','options','PUT','ACTIVE',1,1,0,1,1,NULL,2),
                   (gen_random_uuid(),$1,'BTCUSDT','spot','SELL','NEW',1,1,0,1,1,NULL,NULL),
                   (gen_random_uuid(),$1,'BTCUSDT','spot','BUY','FILLED',1,1,0,1,1,NULL,NULL)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_holdings(user_id,symbol,quantity,locked,cost_basis,avg_price,realized_pnl)
            VALUES ($1,'NONCRYPTO',1,1,5,5,0), ($1,'BTCUSDT',0,0,0,0,100)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_copy_plans(id,user_id,leader,symbol,status,budget,cash,quantity,avg_price,cost_basis,
                                            realized_pnl,fees,fills,started_at,last_bar)
            SELECT gen_random_uuid(),$1,s,'NONCRYPTO',s,5,0,0,0,0,0,0,0,1,1
            FROM unnest(ARRAY['RUNNING','PAUSED','SELLING','EXITING','STOPPED']) AS s
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_alerts(id,user_id,symbol,direction,target,created_at,checked_at)
            VALUES (gen_random_uuid(),$1,'OTHER','below',1,1,1)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_work.recovery(owner,binding,recovery_id,started_at,pending,after_revision)
            VALUES ($1,'fixture',gen_random_uuid(),1,ARRAY[gen_random_uuid()],1)
        """, owner)
        # Inconsistent restored trial data must be blocked, without
        # attempting to contact any of the services named in those tables.
        await conn.execute("""
            INSERT INTO exchange_sandbox_orders(user_id,request_id,venue,binding,client_id,symbol,side,quantity,
                                                 price,status,created_at,updated_at,revision)
            VALUES ($1,gen_random_uuid(),'okx','fixture','demo','BTCUSDT','BUY','1','1','cancel_pending',1,1,0)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_venue_orders(owner,request_id,binding,client_id,fields,notional,status,created_at,
                                               busy_until,revision)
            VALUES ($1,gen_random_uuid(),'fixture','test','{}',1,'unknown',1,0,0)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_venue_plans(id,owner,binding,source_id,epoch,kind,symbol,status,budget,used,cursor)
            VALUES (gen_random_uuid(),$1,'fixture',gen_random_uuid(),gen_random_uuid(),'test','OLD','paused',2,0,0)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_venue_controls(owner,binding,permit,epoch,halted)
            VALUES ($1,'fixture','fixture',gen_random_uuid(),false)
        """, owner)
        await conn.execute("""
            INSERT INTO exchange_demo_rehearsals(user_id,request_id,session_id,binding,proposal,invalidated,started_at)
            VALUES ($1,gen_random_uuid(),gen_random_uuid(),'fixture','{}',false,1)
        """, owner)
        before = await trial_quote_blockers(conn)
        assert before == dict(
            pending_orders=1, positions=2, unresolved_trades=1, holdings=1, copy_plans=4, price_alerts=1,
            venue_orders=1, sandbox_orders=1, venue_plans=1, venue_permits=1, demo_runs=1, recovery=1,
        )
        with pytest.raises(RuntimeError, match="positions=2") as exc:
            async with conn.transaction():
                await ensure_trial_quotes(conn, True)
        assert "NONCRYPTO" not in str(exc.value) and str(owner) not in str(exc.value)
        assert await trial_quote_blockers(conn) == before
        assert not await conn.fetchval("SELECT trial_live_quotes FROM exchange_venue")
        assert await conn.fetchval("SELECT available=900 AND sequence=7 FROM exchange_wallets WHERE user_id=$1", owner)


async def test_quote_switch_waits_for_old_inflight_alert_and_rechecks(database, monkeypatch):
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await init_db(database)
    async with connection(database) as conn, connection(database) as prior:
        owner = await seed(prior)
        await prior.execute("SELECT pg_advisory_lock($1)", LEADER)
        with pytest.raises(RuntimeError, match="exclusive leadership"):
            async with conn.transaction():
                await ensure_trial_quotes(conn, True)
        assert await prior.fetchval("SELECT pg_advisory_unlock($1)", LEADER)

        async def switch():
            async with conn.transaction():
                await ensure_trial_quotes(conn, True)

        async with prior.transaction():
            await prior.execute("""
                INSERT INTO exchange_alerts(id,user_id,symbol,direction,target,created_at,checked_at)
                VALUES (gen_random_uuid(),$1,'DELISTED','above',2,1,1)
            """, owner)
            switching = asyncio.create_task(switch())
            async with asyncio.timeout(3):
                while not await prior.fetchval("SELECT pg_backend_pid() = ANY(pg_blocking_pids($1))",
                                               conn.get_server_pid()):
                    await asyncio.sleep(.01)
        with pytest.raises(RuntimeError, match="price_alerts=1"):
            await switching
        assert await conn.fetchval("SELECT NOT trial_live_quotes FROM exchange_venue")
