"""Exercise backup, recovery and non-destructive cutover using disposable containers only."""

import argparse
import asyncio
import json
import time
from math import ceil
import secrets
import socket
import tempfile
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
from exchange_adjacent import adjacent_roundtrip
from exchange_batch import batch_id
from exchange_resilience import (
    burst_and_failover, checkout_revision, elapsed, process_failover, rollback, roundtrips, unpack_candidate, unpack_previous,
)
from cryptography.fernet import Fernet
from sqlalchemy import select, text

from fd_paper_trading.api.app import create_app
from fd_paper_trading.paper_exchange import venue_bindings
from fd_paper_trading.paper_exchange import order_history, venue_accounts, venue_book, venue_config, venue_control, venue_orders, venue_statement
from fd_paper_trading.paper_exchange.access import Recovery
from fd_paper_trading.paper_exchange.authenticator import Authenticator
from fd_paper_trading.paper_exchange.demo_records import DemoRun
from fd_paper_trading.paper_exchange.venue_amend import Amendment
from fd_paper_trading.paper_exchange.database_backup import (
    DATABASE, BackupError, _docker, audit_restored, isolated, pin_local_docker, read, save, verify,
)
from fd_paper_trading.paper_exchange.trial_models import TrialChallenge
from fd_paper_trading.persistence.base import create_database, init_db
from fd_paper_trading.persistence.models import ApiToken

VENUE = "local_synthetic"


def _fixture_account(uid):
    # Never rewrite the process environment. Restoring empty variables via
    # putenv on Windows can remove Git's empty config entries for child processes.
    fixture = {
        "FD_DRILL_READ_KEY": "fixture-read", "FD_DRILL_READ_SECRET": "fixture-read-only",
        "FD_DRILL_WRITE_KEY": "fixture-write", "FD_DRILL_WRITE_SECRET": "fixture-write-only",
    }
    with patch.object(venue_bindings, "os", SimpleNamespace(getenv=fixture.get)):
        return venue_config.Account(
            owner=uid, id="drill", venue="binance", uid="4242", read_env="FD_DRILL_READ",
            write_env="FD_DRILL_WRITE", max_order="100", max_daily="300", allow_auto=True, private_stream=True,
        )


def seed_external(session, uid, instance, now):
    """Offline records only. No operator configuration, network client or actual grants."""
    account = _fixture_account(uid)
    assert account.can_write
    scope = dict(owner=uid, binding=account.binding)
    state = SimpleNamespace(exchange_instance=instance)
    control = venue_control.Control(**scope, permit=venue_control.permit(state, account), epoch=uuid4(), halted=False)
    without_stream = account.model_copy(update={"private_stream": False})
    assert control.permit != venue_control.permit(state, without_stream)
    control.keys_version, control.keys_checked_at = control.permit, now
    for started in (None, now):
        session.add(DemoRun(user_id=uid, session_id=uuid4(), binding="drill", started_at=started,
                            proposal={"quantity": "0.00004", "price": "50000"}, finished_at=started))
    plan = venue_control.Plan(**scope, id=uuid4(), source_id=uuid4(), epoch=control.epoch, status="active",
                              kind="copy", symbol="BTCUSDT", budget=Decimal(100), used=Decimal(60), cursor=3)
    venue_control.audit(session, account, "plan_authorize", plan.id)
    fields = dict(symbol="BTCUSDT", product="spot", side="BUY", price="20000", quantity="0.001",
                  margin_mode="cash", position_mode="net", leverage="1", reduce_only=False)
    orders = [
        venue_control.VenueOrder(
            **scope, request_id=uuid4(), client_id=uuid4().hex, plan_id=plan.id,
            fields=fields, notional=Decimal(20), status=status, created_at=now,
            venue_order_id=remote_id, filled=filled, revision=2,
        )
        for status, remote_id, filled in (
            ("unknown", None, None), ("partial", "123", "0.0004"), ("cancel_pending", "124", "0"),
        )
    ]
    # The cutover must preserve an ambiguous in-flight amendment. Recovery
    # may verify the original order, but must never replay the write.
    orders[0].venue_order_id = "122"
    orders[0].plan_id = None
    attempt = Amendment(owner=uid, request_id=uuid4(), target=orders[0].request_id, revision=1,
                        previous={"price": "20000", "quantity": "0.001"},
                        proposed={"price": "20000", "quantity": "0.0008"}, at=now, status="pending")
    orders[0].routing = {"pending": dict(attempt.proposed, request_id=str(attempt.request_id))}
    session.add(attempt)
    balance = dict(asset="USDT", total="100", free="80", locked="20", price="1")
    snapshot = venue_accounts.VenueSnapshot(
        user_id=uid, binding=account.binding, read_key=account.key_id(), synced_at=now, revision=5, cursor=now,
        data=dict(balances=[balance], positions=[], instruments=[], complete=True, matched=True, changes=[]),
    )
    event = venue_accounts.VenueEvent(
        user_id=uid, binding=account.binding, at=now, event_key="fill:spot:BTCUSDT:42",
        data=dict(kind="fill", id="42", order_id="123", product="spot", symbol="BTCUSDT", side="BUY", fee="-0.01",
                  fee_asset="USDT", at=now, quantity="0.0004", price="20000", status="filled"),
    )
    partial = venue_accounts.VenueEvent(
        user_id=uid, binding=account.binding, at=now - 600, event_key="order:spot:BTCUSDT:125",
        data=dict(kind="order", id="125", product="spot", symbol="BTCUSDT", side="BUY", at=now - 600,
                  quantity="1", filled="0.4", price="10", status="partial"),
        opening_fill=dict(at=now - 600, side="BUY", filled="0.4"),
    )
    session.add(partial)
    snapshot.data["ledger"] = True
    posting = venue_book.posting(dict(kind="deposit", id="payment", at=now, asset="USDT", amount="1", fee="0"))
    day = venue_statement.VenueDay(
        **scope, day=now // 86400, opened_at=now - 60, through=now, opening={"USDT": "99"}, closing={"USDT": "100"},
        lines=venue_book.statement({"USDT": "99"}, {"USDT": "100"}, [posting]), count=1, issues=[], blocked=False,
        points=[dict(at=now, usdt="100", unpriced=[])],
    )
    session.add_all([control, plan, snapshot, event, *orders, day, venue_statement.VenuePosting(
        **scope, event_key="deposit:payment", at=now, day=day.day, data=posting,
    )])
    for order in orders:
        order_history.record(session, order, account.adapter, "fetch", account.id)
    return account, control, plan, snapshot, event, orders


async def check_external(url, seeded, *, legacy=False):
    account, original, plan, snapshot, event, orders = seeded
    key = account.owner, account.binding
    db = create_database(url)
    try:
        async with db.session_factory() as session:
            control = await session.get(venue_control.Control, key)
            assert original.permit and original.permit != venue_control.permit(
                SimpleNamespace(exchange_instance=uuid4()), account
            )
            assert control.permit is None and not control.halted
            assert control.keys_version is None and control.keys_checked_at is None
            demo = (await session.scalars(select(DemoRun))).one()
            assert demo.started_at and demo.invalidated
            paused = await session.get(venue_control.Plan, plan.id)
            assert paused.status == "paused" and paused.cursor == plan.cursor and paused.used == plan.used
            audit = await session.scalar(select(venue_control.VenueAudit).where(
                venue_control.VenueAudit.request_id == plan.id
            ))
            assert audit.action == "plan_authorize"
            stored = await session.get(venue_accounts.VenueSnapshot, key)
            from fd_paper_trading.paper_exchange import recovery_gate
            recovery = await recovery_gate.status(session, account)
            if not legacy:
                assert recovery["missing_orders"] == 1
                assert len(recovery["gap_requests"]) == 1
                assert not recovery["orders_verified"] and not recovery["unidentified_orders"]
            assert recovery["pending"] == len(orders) and not recovery["can_confirm"]
            assert stored.cursor == snapshot.cursor and stored.data["balances"] == snapshot.data["balances"]
            assert not stored.data["complete"] and not stored.data["matched"]
            assert stored.data["changes"] == ["restore_required"]
            history = await session.get(venue_accounts.VenueEvent, (*key, event.event_key))
            assert history.data == event.data
            partial = await session.get(venue_accounts.VenueEvent, (*key, "order:spot:BTCUSDT:125"))
            assert partial.opening_fill == (None if legacy else dict(at=partial.at, side="BUY", filled="0.4"))
            for order in orders:
                record = await session.get(venue_control.VenueOrder, (account.owner, order.request_id))
                expected_order = order.public()
                if legacy:
                    expected_order.pop("pending", None)
                assert record.public() == expected_order
                if not legacy and record.routing:
                    action = await session.get(Amendment, (account.owner, UUID(record.routing["pending"]["request_id"])))
                    assert action.status == "pending" and action.target == order.request_id
                change = await session.scalar(select(order_history.OrderChange).where(
                    order_history.OrderChange.owner == account.owner,
                    order_history.OrderChange.origin == "live",
                    order_history.OrderChange.reference == str(order.request_id),
                ))
                if legacy:
                    assert change is None
                else:
                    assert (change.status, change.filled, change.account) == (order.status, order.filled, account.id)
                assert await venue_orders.duplicate(session, account, order.request_id, order.fields, order.plan_id)
            original = (await venue_statement.report(session, account))["statement"]
            if legacy:
                assert not original
            else:
                assert original["count"] == 1 and original["entries"][0]["id"] == "payment"
            # Repeated post-cutover observations without the missing debit
            # must not clear reconciliation. Roll back this synthetic probe.
            view = dict(snapshot.data, balances=[dict(snapshot.data["balances"][0], total="98", free="78")])
            for _ in range(2):
                changes = []
                await venue_statement.reconcile(session, account, stored, view, [], [], snapshot.synced_at, changes)
                assert {"ledger_difference", "restore_required", "USDT -2"} <= set(changes)
                assert (await venue_statement.report(session, account))["unresolved"]
            movements = [dict(kind="transfer", at=snapshot.synced_at, asset="USDT", amount="-2", id="late", fee="0")]
            changes = []
            await venue_statement.reconcile(session, account, stored, view, [], movements, snapshot.synced_at, changes)
            assert not changes and not (await venue_statement.report(session, account))["unresolved"]
            await session.rollback()
    finally:
        await db.engine.dispose()


async def upgrade_legacy(url):
    app = create_app(database_url=url, paper_only=True, paper_exchange=True)
    try:
        await init_db(app.state.db)
    finally:
        await app.state.exchange_lab.close()
        await app.state.db.engine.dispose()


async def seed(url, factor_key):
    app = create_app(database_url=url, paper_only=True, paper_exchange=True)
    app.state.exchange_factor_key = factor_key
    app.state.exchange_clock = lambda: 1797840082  # An exact synthetic tick.
    await init_db(app.state.db)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            account = dict(email=f"test-{uuid4().hex}@example.invalid", password=secrets.token_hex(16))
            (await c.post("/api/v1/auth/register", json=account)).raise_for_status()
            response = await c.post("/api/v1/auth/login", json=account)
            c.headers["Authorization"] = "Bearer " + response.json()["access_token"]
            now = app.state.exchange_clock()
            for fields in [dict(time_in_force="FOK"), dict(limit_price="100", post_only=True)]:
                body = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02",
                            quoted_at=now, request_id=str(uuid4()), **fields)
                (await c.post("/api/v1/exchange/orders", json=body)).raise_for_status()
            report = (await c.post("/api/v1/exchange/accounting/reconcile")).json()
            assert report["ok"] and report["sequence"] == 3
            (await c.post("/api/v1/exchange/developer/keys", json={
                "name": "recovery-drill", "scope": "read", "days": 7, "request_id": str(uuid4()),
                "password": account["password"],
            })).raise_for_status()
            (await c.post("/api/v1/exchange/developer/webhooks", json={
                "url": "http://127.0.0.1:39481/webhook", "request_id": str(uuid4()),
                "password": account["password"],
            })).raise_for_status()
            uid = UUID((await c.get("/api/v1/exchange/portfolio")).json()["user"]["id"])
            async with app.state.db.session_factory.begin() as session:
                session.add(ApiToken(user_id=uid, token_hash=secrets.token_hex(32)))
                session.add(Recovery(user_id=uid, digest=secrets.token_hex(32)))
                # Simulate outstanding links without enabling trial delivery.
                for purpose in ("invite", "reset"):
                    session.add(TrialChallenge(
                        email=account["email"], purpose=purpose, digest=secrets.token_hex(32),
                        user_id=uid if purpose == "reset" else None, created_at=now, expires_at=now + 900,
                    ))
                sealed = Fernet(factor_key).encrypt(uid.bytes + secrets.token_bytes(20))
                session.add(Authenticator(user_id=uid, sealed_seed=sealed, last_counter=1,
                                          backup_digests=[secrets.token_hex(32)]))
                return seed_external(session, uid, app.state.exchange_instance, now)
    finally:
        await app.state.exchange_lab.close()
        await app.state.db.engine.dispose()


def must_reject(operation):
    try:
        operation()
    except BackupError:
        return
    raise AssertionError("Unverified archive was accepted")


async def check_offline_guards(sandbox, url):
    sandbox.require_offline()
    assert sandbox.app_port is None
    with socket.create_server(("127.0.0.1", 0)) as app:
        attached = replace(sandbox, app_port=app.getsockname()[1])
        must_reject(attached.require_offline)
    db = create_database(url)
    try:
        async with db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            must_reject(sandbox.require_offline)
    finally:
        await db.engine.dispose()


def drill(directory, previous_release=False, adjacent_release=False):
    if not __debug__:
        raise RuntimeError("Recovery checks require Python assertions enabled")
    revision = checkout_revision() if adjacent_release else None
    pin_local_docker()
    if previous_release:
        unpack_previous(directory)
    report = dict(scope="offline", source=VENUE, version="6.0", batch=batch_id(), at=int(time.time()))
    if adjacent_release:
        report["release"] = revision
        candidate = directory / "candidate"
        unpack_candidate(candidate, revision)
        for name, (pin, schema) in roundtrips().items():
            report[name] = adjacent_roundtrip(directory / name, pin, schema, candidate, revision)
    box = Fernet(Fernet.generate_key())
    factor_key = Fernet.generate_key()
    file = directory / "recovery.fdbackup"
    with isolated(VENUE) as (sandbox, url):
        switch_ms = asyncio.run(process_failover(directory, url, factor_key))
        external = asyncio.run(seed(url, factor_key))
        asyncio.run(check_offline_guards(sandbox, url))
        report["rollback"] = rollback(directory, url, factor_key, previous_release)
        backup_point = time.perf_counter()
        save(sandbox, file, box)
        must_reject(lambda: read(file, box, "public"))
        must_reject(lambda: read(file, Fernet(Fernet.generate_key()), VENUE))
        damaged = directory / "damaged.fdbackup"
        damaged.write_bytes(file.read_bytes()[:-24])
        must_reject(lambda: read(damaged, box, VENUE))
        dump = read(file, box, VENUE)
        must_reject(lambda: asyncio.run(audit_restored(url, VENUE, Fernet.generate_key())))
        expected = verify(dump, VENUE, factor_key)
        assert expected == dict(source=VENUE, entries=3, wallets=1, holdings=1, open_orders_and_positions=1)

        # Commit real synthetic commands after the backup. Count their gap
        # independently of the deliberately corrupted balance below.
        report.update(asyncio.run(burst_and_failover(url)))
        report["failover"]["process_restart_ms"] = switch_ms
        # This post-checkpoint intent is absent from the restored order list.
        # The owner must see a discrepancy, not a replacement transaction.
        sandbox.sql("""INSERT INTO exchange_venue_orders
            (owner,request_id,binding,client_id,fields,notional,status,created_at,busy_until,revision)
            SELECT owner,gen_random_uuid(),binding,replace(gen_random_uuid()::text,'-',''),fields,notional,
                   'unknown',created_at+1,0,1 FROM exchange_venue_orders LIMIT 1""")
        before = int(sandbox.sql("SELECT count(*) FROM exchange_entries"))
        assert before > expected["entries"]
        # Deliberate inconsistency only inside this generated, ephemeral test instance.
        sandbox.sql("UPDATE exchange_wallets SET available = available + 1")
        damaged_db = directory / "bad-balance.fdbackup"
        save(sandbox, damaged_db, box)
        must_reject(lambda: verify(read(damaged_db, box, VENUE), VENUE, factor_key))
        old_cash = sandbox.sql("SELECT available FROM exchange_wallets")
        failure = time.perf_counter()
        measurements = {}
        saved = sandbox.activate(dump, measurements=measurements)
        assert measurements["missing_orders"] == measurements["held_accounts"] == 1
        assert measurements["unassigned_orders"] == 0
        assert sandbox.sql("SELECT count(*) FROM exchange_venue_orders", saved) == "4"
        assert sandbox.sql("SELECT count(*) FROM exchange_venue_orders") == "3"
        assert sandbox.sql("SELECT EXISTS (SELECT 1 FROM pg_stats WHERE schemaname = 'public' "
                           "AND tablename = 'exchange_venue_orders' AND attname = 'owner')") == "t"
        assert sandbox.sql("SELECT available FROM exchange_wallets", saved) == old_cash
        assert sandbox.sql("SELECT available FROM exchange_wallets") != old_cash
        assert sandbox.sql("SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL", saved) == "1"
        assert sandbox.sql("SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL") == "0"
        for query in ("SELECT count(*) FROM exchange_developer_keys WHERE revoked_at IS NULL",
                      "SELECT count(*) FROM exchange_webhooks WHERE sealed IS NOT NULL"):
            assert sandbox.sql(query, saved) == "1"
            assert sandbox.sql(query) == "0"
        assert sandbox.sql("SELECT count(*) FROM exchange_trial_challenges WHERE revoked_at IS NULL", saved) == "2"
        assert sandbox.sql("SELECT count(*) FROM exchange_trial_challenges WHERE revoked_at IS NOT NULL") == "2"
        assert sandbox.sql("SELECT count(*) FROM exchange_sessions") == "0"
        assert sandbox.sql("SELECT count(*) FROM exchange_recovery") == "0"
        assert sandbox.sql("SELECT cardinality(backup_digests) FROM exchange_authenticators") == "0"
        assert sandbox.sql("SELECT count(*) FROM exchange_venue_controls WHERE permit IS NOT NULL", saved) == "1"
        assert sandbox.sql("SELECT status FROM exchange_venue_plans", saved) == "active"
        assert sandbox.sql("SELECT count(*) FROM exchange_demo_rehearsals WHERE NOT invalidated", saved) == "2"
        asyncio.run(check_external(url, external))
        assert asyncio.run(audit_restored(url, VENUE, factor_key)) == expected
        restored = int(sandbox.sql("SELECT count(*) FROM exchange_entries"))
        assert int(sandbox.sql("SELECT count(*) FROM exchange_entries", saved)) == before
        new_entries = report["peak"]["ledger_effects"] + report["failover"]["fresh_effects"]
        assert measurements["missing_entries"] == before - restored == new_entries + 4  # four new wallets
        assert sandbox.sql("SELECT count(*) FROM exchange_work.pulse") == "0"
        assert sandbox.sql("SELECT count(*) FROM exchange_work.fd_pgqueuer") == "0"
        report["restore"] = dict(rto_ms=elapsed(failure), gap_seconds=ceil(failure - backup_point),
                                 **measurements, retained_entries=before,
                                 pending_orders=len(external[-1]), disposition="held_for_review")
        # V4.8 archives have orders but no transition log. Startup adds the
        # empty journal without synthesizing past confirmations or grants.
        sandbox.sql("UPDATE exchange_venue_snapshots SET data = data - 'ledger'")
        sandbox.sql("ALTER TABLE exchange_venue_orders DROP COLUMN routing, DROP COLUMN review_revision")
        sandbox.sql("ALTER TABLE exchange_venue_events DROP COLUMN opening_fill")
        previous = _docker("exec", sandbox.container, "pg_dump", "-U", "postgres", "-Fc",
                           "--no-owner", "--no-privileges", "-N", "exchange_work",
                           "--exclude-table=exchange_schema_version", "--exclude-table=exchange_venue_order_changes*",
                           "--exclude-table=exchange_venue_days*", "--exclude-table=exchange_venue_postings*",
                           "--exclude-table=exchange_venue_amendments*", DATABASE)
        sandbox.activate(previous)
        assert sandbox.sql("SELECT to_regclass('exchange_venue_order_changes') IS NULL") == "t"
        asyncio.run(upgrade_legacy(url))
        asyncio.run(check_external(url, external, legacy=True))
        # V4.4 snapshots have controls without the new verification fields.
        sandbox.sql("ALTER TABLE exchange_venue_controls DROP COLUMN keys_version, DROP COLUMN keys_checked_at")
        prior = _docker("exec", sandbox.container, "pg_dump", "-U", "postgres", "-Fc",
                        "--no-owner", "--no-privileges", "-N", "exchange_work",
                           "--exclude-table=exchange_schema_version", "--exclude-table=exchange_demo_*", DATABASE)
        sandbox.activate(prior)
        assert asyncio.run(audit_restored(url, VENUE, factor_key)) == expected
        # A pre-V3.9 archive has no external accounts. Exercise the same
        # activation cleanup on that schema in this disposable instance.
        legacy = _docker("exec", sandbox.container, "pg_dump", "-U", "postgres", "-Fc",
                         "--no-owner", "--no-privileges", "-N", "exchange_work",
                           "--exclude-table=exchange_schema_version", "--exclude-table=exchange_venue_*",
                         "--exclude-table=exchange_demo_*", DATABASE)
        assert verify(legacy, VENUE, factor_key) == expected
        sandbox.activate(legacy)
        assert sandbox.sql("SELECT to_regclass('exchange_venue_controls') IS NULL") == "t"
        assert asyncio.run(audit_restored(url, VENUE, factor_key)) == expected
    if adjacent_release and checkout_revision() != revision:
        raise RuntimeError("Checkout changed during release checks")
    print("Recovery drill passed. Verified local and external records, revoked grants and retained database.")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Create an aggregate offline rehearsal JSON file")
    parser.add_argument("--previous-release", action="store_true", help="Smoke the pinned V5.1 Git revision")
    parser.add_argument("--adjacent-release", action="store_true",
                        help="Upgrade from the pinned adjacent release, roll back and upgrade again")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        results = drill(Path(tmp), args.previous_release, args.adjacent_release)
    print(json.dumps(results))
    if args.report:
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(results, stream, indent=2)
            stream.write("\n")
