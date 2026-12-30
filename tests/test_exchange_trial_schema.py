"""Verify admission policy survives restart, upgrades and old application rehearsals."""
import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from fd_paper_trading.paper_exchange import migrate, observer, ops_cli
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge, trial_enabled
from fd_paper_trading.persistence.base import ExchangeBase, LocalExerciseBase, create_database, init_db


@pytest.fixture
async def database(empty_exchange_database_url):
    db = create_database(empty_exchange_database_url)
    db.local_schemas = (LocalExerciseBase.metadata, ExchangeBase.metadata)
    try:
        yield db
    finally:
        await db.engine.dispose()


def test_trial_switch_is_explicit(monkeypatch):
    monkeypatch.delenv("FD_TRIAL_ENABLED", raising=False)
    assert not trial_enabled()
    for invalid in ("", "true", " 1", "off"):
        monkeypatch.setenv("FD_TRIAL_ENABLED", invalid)
        with pytest.raises(ValueError, match="FD_TRIAL_ENABLED"):
            trial_enabled()


async def test_trial_binding_survives_restarts_and_refuses_unsafe_rollback(database, monkeypatch):
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    db, source = database, database.exchange_source
    await asyncio.gather(init_db(db), init_db(db))
    async with db.engine.begin() as conn:
        workspace = await conn.scalar(text("SELECT workspace_id FROM exchange_venue WHERE trial_mode"))
        assert workspace
        for target in ("venue_94_quotes", "venue_93_public", "venue_92_manual", "venue_90_privacy", "venue_89_feedback",
                       "venue_87_customer", "venue_84_mobile", migrate.BASE):
            with pytest.raises(RuntimeError, match="open registration"):
                await migrate.rollback_plan(conn, source, target)
            with pytest.raises(RuntimeError, match="open registration"):
                await migrate.migrate(conn, source, target)
        with pytest.raises(RuntimeError, match="Trial databases cannot roll back"):
            await conn.run_sync(migrate._run, "venue_84_mobile", True)
        assert await migrate.current(conn) == migrate.HEAD
    assert "database" not in (await observer.poll(db, source))["alerts"]
    monkeypatch.delenv("FD_TRIAL_ENABLED")
    with pytest.raises(RuntimeError, match="trial mode mismatch"):
        await init_db(db)
    with pytest.raises(RuntimeError, match="trial mode mismatch"):
        await ops_cli.worker(db, source, once=True)
    assert await observer.poll(db, source) == {"alerts": ["database"]}
    db.local_schemas = (LocalExerciseBase.metadata,)
    with pytest.raises(RuntimeError, match="trial mode mismatch"):
        await init_db(db)
    async with db.engine.connect() as conn:
        assert await conn.scalar(text("SELECT workspace_id FROM exchange_venue WHERE trial_mode")) == workspace


async def test_trial_requires_an_unmodified_empty_synthetic_database(database, monkeypatch):
    db = database
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    db.exchange_source = "public"
    with pytest.raises(RuntimeError, match="synthetic"):
        await init_db(db)
    db.exchange_source = "local_synthetic"
    async with db.engine.begin() as conn:
        assert not await conn.scalar(text("SELECT to_regclass('users') IS NOT NULL"))
        await conn.execute(text("CREATE TABLE legacy (id integer)"))
    with pytest.raises(RuntimeError, match="empty database"):
        await init_db(db)
    async with db.engine.connect() as conn:
        assert not await conn.scalar(text("SELECT to_regclass('users') IS NOT NULL"))


async def test_upgrade_previous_venue_keeps_mode_and_adds_challenge_invariants(database, monkeypatch):
    db = database
    await init_db(db)
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    with pytest.raises(RuntimeError, match="trial mode mismatch"):
        await init_db(db)
    monkeypatch.setenv("FD_TRIAL_ENABLED", "0")
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_84_mobile")
        await conn.execute(text("DROP TABLE exchange_trial_challenges"))
        await conn.execute(text("ALTER TABLE exchange_venue DROP COLUMN trial_mode"))
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    with pytest.raises(RuntimeError, match="trial mode mismatch"):
        await init_db(db)
    monkeypatch.setenv("FD_TRIAL_ENABLED", "0")
    await init_db(db)
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        assert await conn.scalar(text("SELECT trial_mode FROM exchange_venue")) is False
        invite = dict(email="example@offline.invalid", purpose="invite", digest="a" * 64, created_at=1, expires_at=2)
        table = TrialChallenge.__table__
        assert await conn.scalar(table.insert().values(**invite).returning(table.c.id))
        for change in [dict(digest="b" * 64), dict(email="other@offline.invalid"),
                       dict(purpose="reset", digest="b" * 64), dict(purpose="other", digest="b" * 64)]:
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(table.insert().values(**(invite | change)))
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP CONSTRAINT uq_exchange_trial_digest"))
    with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
        await init_db(db)


async def test_v87_upgrade_pins_existing_invites_to_the_default_batch(database, monkeypatch):
    db = database
    await init_db(db)
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_87_customer")
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP COLUMN batch"))
        await conn.execute(text("UPDATE exchange_venue SET trial_mode = true WHERE id = 1"))
        await conn.execute(text("""
            INSERT INTO exchange_trial_challenges (id,email,purpose,digest,created_at,expires_at)
            VALUES (gen_random_uuid(),'trial@example.com','invite',repeat('b',64),100,200)
        """))
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await init_db(db)
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        assert await conn.scalar(text("SELECT batch FROM exchange_trial_challenges")) == "default"
        assert await conn.scalar(text("SELECT trial_mode FROM exchange_venue")) is True
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP COLUMN batch"))
    with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
        await init_db(db)


async def test_v89_upgrade_keeps_active_members_and_detects_missing_retirement_column(database, monkeypatch):
    db = database
    await init_db(db)
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_89_feedback")
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP COLUMN retired_at"))
        await conn.execute(text("UPDATE exchange_venue SET trial_mode = true WHERE id = 1"))
        await conn.execute(text("""
            INSERT INTO exchange_trial_challenges (id,email,purpose,digest,created_at,expires_at,batch)
            VALUES (gen_random_uuid(),'pilot@example.com','invite',repeat('c',64),100,200,'pilot')
        """))
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await init_db(db)
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        assert (await conn.execute(text("SELECT batch, retired_at FROM exchange_trial_challenges"))).one() == (
            "pilot", None)
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP COLUMN retired_at"))
    with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
        await init_db(db)


async def test_v90_upgrade_preserves_operator_balance_and_bound_invites(database, monkeypatch):
    db = database
    await init_db(db)
    async with db.engine.begin() as conn:
        # The rehearsal downgrade deliberately retains additive columns.
        # Reconstruct the actual V9.0 layout before seeding the previous release.
        await migrate.rollback(conn, db.exchange_source, "venue_90_privacy")
        await conn.execute(text("""
            ALTER TABLE exchange_trial_challenges DROP COLUMN delivery,
                DROP COLUMN initial_usdt, ALTER COLUMN email SET NOT NULL
        """))
        await conn.execute(text("ALTER TABLE exchange_wallets DROP COLUMN initial_usdt"))
        await conn.execute(text("UPDATE exchange_venue SET trial_mode = true WHERE id = 1"))
        owner = await conn.scalar(text("""
            INSERT INTO users(id,email,password_hash,is_active,is_admin,created_at)
            VALUES (gen_random_uuid(),'operator@example.com','!',true,true,now()) RETURNING id
        """))
        await conn.execute(text("""
            INSERT INTO exchange_wallets(user_id,available,sequence) VALUES (:owner,8765,3)
        """), {"owner": owner})
        await conn.execute(text("""
            INSERT INTO exchange_trial_challenges
                (id,email,purpose,digest,created_at,expires_at,consumed_at,user_id,issued_by,batch)
            VALUES
                (gen_random_uuid(),'operator@example.com','invite',repeat('a',64),100,200,150,:owner,NULL,'default'),
                (gen_random_uuid(),'pilot@example.com','invite',repeat('b',64),200,4102444800,NULL,NULL,:owner,'pilot')
        """), {"owner": owner})

    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    await init_db(db)
    await init_db(db)
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        operator = (await conn.execute(text("""
            SELECT u.id,u.is_active,u.is_admin,w.available,w.sequence,w.initial_usdt,i.delivery,i.consumed_at
            FROM users u JOIN exchange_wallets w ON w.user_id=u.id
            JOIN exchange_trial_challenges i ON i.user_id=u.id
        """))).one()
        assert tuple(operator) == (owner, True, True, 8765, 3, 10000, "email", 150)
        invite = (await conn.execute(text("""
            SELECT email,batch,digest,expires_at,initial_usdt,delivery FROM exchange_trial_challenges
            WHERE issued_by=:owner AND consumed_at IS NULL AND revoked_at IS NULL
        """), {"owner": owner})).one()
        assert tuple(invite) == ("pilot@example.com", "pilot", "b" * 64, 4102444800, 10000, "email")
        table = TrialChallenge.__table__
        base = dict(email=None, purpose="invite", delivery="manual", issued_by=owner, created_at=100, expires_at=200)
        for digest in ("c", "d"):
            await conn.execute(table.insert().values(**base, digest=digest * 64))
        candidate = dict(base, digest="e" * 64)
        for change in [
            dict(email="pilot@example.com"), dict(digest="c" * 64), dict(delivery="email"),
            dict(issued_by=None), dict(consumed_at=120), dict(initial_usdt=0), dict(initial_usdt=1000001),
        ]:
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(table.insert().values(**(candidate | change)))
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(text("UPDATE exchange_wallets SET initial_usdt=0"))
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP CONSTRAINT ck_trial_delivery"))
    with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
        await init_db(db)


async def test_v92_upgrade_preserves_reserved_seat_and_validates_public_receipts(database, monkeypatch):
    db = database
    await init_db(db)
    table = TrialChallenge.__table__
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_92_manual")
        await conn.execute(text("UPDATE exchange_venue SET trial_mode = true WHERE id = 1"))
        owner = await conn.scalar(text("""
            INSERT INTO users(id,email,password_hash,is_active,is_admin,created_at)
            VALUES (gen_random_uuid(),'operator@example.com','!',true,true,now()) RETURNING id
        """))
        await conn.execute(table.insert().values(purpose="invite", email=None, delivery="manual", issued_by=owner,
                                                  digest="e" * 64, initial_usdt=4321, batch="pilot",
                                                  created_at=1, expires_at=4102444800))
        with pytest.raises(IntegrityError):
            async with conn.begin_nested():
                await conn.execute(table.insert().values(purpose="signup", delivery="public", user_id=owner,
                                                          email="operator@example.com", digest="b" * 64,
                                                          created_at=1, consumed_at=1, expires_at=2))
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    monkeypatch.setenv("FD_TRIAL_PUBLIC_SIGNUP", "1")
    await init_db(db)
    await init_db(db)
    async with db.engine.begin() as conn:
        assert await migrate.current(conn) == migrate.HEAD
        previous = (await conn.execute(text("""
            SELECT email,issued_by,delivery,batch,initial_usdt,digest,consumed_at
            FROM exchange_trial_challenges WHERE purpose='invite'
        """))).one()
        assert tuple(previous) == (None, owner, "manual", "pilot", 4321, "e" * 64, None)
        uid = await conn.scalar(text("""
            INSERT INTO users(id,email,password_hash,is_active,is_admin,created_at)
            VALUES (gen_random_uuid(),'member@example.com','!',true,false,now()) RETURNING id
        """))
        base = dict(purpose="signup", email="member@example.com", delivery="public", batch="public",
                    created_at=200, expires_at=201, consumed_at=200, user_id=uid, digest="d" * 64)
        for change in [dict(email=None), dict(user_id=None), dict(issued_by=owner), dict(consumed_at=None),
                       dict(revoked_at=200), dict(initial_usdt=5678), dict(delivery="email"), dict(purpose="invite")]:
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(table.insert().values(**(base | change)))
        await conn.execute(table.insert().values(**base))
        await conn.execute(text("ALTER TABLE exchange_trial_challenges DROP CONSTRAINT ck_trial_public"))
    with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
        await init_db(db)
