"""Synthetic recovery proofs, including data drift invisible to row counts."""
import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate, recovery_probe, recovery_proof
from fd_paper_trading.paper_exchange.work_store import LEADER
from test_paper_exchange import order, submit, venue


def attach_proofs(site, at):
    """Matching frozen-site evidence for the release matrix tests."""
    metadata = {k: site[k] for k in ("version", "target", "source", "release", "workspace_id")}
    summary = dict(wallets=2, entries=12, orders=5, ledger_digest="1" * 64, funds_digest="2" * 64,
                   orders_digest="3" * 64, controls_digest="a" * 64, sealed_controls_digest="a" * 64,
                   strategies_digest="b" * 64, days_digest="c" * 64, blocked_days=0)
    end = at * 1000

    def snapshot(offset, *, old=False, other=False):
        row = dict(**metadata, mode="target", revision=migrate.HEAD, started_ms=end - offset - 10,
                   finished_ms=end - offset, host=("4" if other else "5") * 64, cluster=("6" if other else "7") * 64,
                   inventory=summary.copy(), failures=0, unresolved=0)
        if old:
            row.update(release="8" * 40 if site["release"] != "8" * 40 else "9" * 40,
                       revision="venue_651_operations")
        return row

    checks = site["checks"]
    checks["restore"]["observation"] = dict(operation="restore", backup_ms=end - 180, failure_ms=end - 180,
                                            snapshots=[snapshot(300), snapshot(0, other=True)])
    checks["rollback"]["observation"] = dict(operation="rollback", snapshots=[
        snapshot(300, old=True), snapshot(200), snapshot(100, old=True), snapshot(0),
    ])


@pytest.fixture
def site():
    data = dict(version="7.5", target="alpha", release="d" * 40, workspace_id=str(uuid4()), source="local_synthetic",
                checks=dict(restore=dict(at=100, rto_ms=180, gap_seconds=0, missing_entries=0,
                                         recovered_entries=0, unresolved=0),
                            rollback=dict(at=100, duration_ms=100, errors=0)))
    attach_proofs(data, 100)
    return data


@pytest.mark.parametrize("key", ["restore", "rollback"])
def test_release_proofs_recompute_timing_and_publish_only_counters(site, key):
    item = site["checks"][key]
    ok, metrics, at = recovery_proof.check_proof(item, site, key)
    assert ok and at == 100 and metrics["started_at"] == 99
    assert all(type(n) is int for n in metrics.values())
    name = "rto_ms" if key == "restore" else "duration_ms"
    assert metrics[name] == item[name]
    item[name] -= 1
    assert not recovery_proof.check_proof(item, site, key)[0]


@pytest.mark.parametrize("key", ["restore", "rollback"])
@pytest.mark.parametrize(("field", "wrong"), [
    ("host", "5" * 64), ("cluster", "7" * 64), ("release", "f" * 40), ("workspace_id", "d3dd7327-614f-4e73-9b44-9859c72d454f"),
    ("revision", "venue_unknown"), ("source", "public"), ("target", "another"), ("mode", "rehearsal"),
    ("failures", 1), ("unresolved", 1), ("started_ms", 100), ("finished_ms", 101000), ("unresolved", False),
])
def test_wrong_site_stale_and_incomplete_observations_cannot_pass(site, key, field, wrong):
    item = site["checks"][key]
    dest = item["observation"]["snapshots"][-1]
    if key == "rollback" and field in ("host", "cluster"):
        wrong = "f" * 64
    dest[field] = wrong
    result = recovery_proof.check_proof(item, site, key)
    assert not result or not result[0]


@pytest.mark.parametrize("key", ["restore", "rollback"])
@pytest.mark.parametrize("field", ["ledger_digest", "orders_digest", "funds_digest", "controls_digest",
                                   "strategies_digest", "sealed_controls_digest", "days_digest"])
def test_unmodified_counts_are_not_enough(site, key, field):
    item = site["checks"][key]
    item["observation"]["snapshots"][1]["inventory"][field] = "9" * 64
    ok, measured, _ = recovery_proof.check_proof(item, site, key)
    assert not ok and "missing_entries" not in measured
    assert measured[field.removeprefix("sealed_").replace("_digest", "_changed")] == 1


def test_only_restore_applies_the_seal_and_only_to_the_expected_source(site):
    item = site["checks"]["restore"]
    source, restored = item["observation"]["snapshots"]
    source["inventory"]["controls_digest"] = "e" * 64
    assert recovery_proof.check_proof(item, site, "restore")[0]
    restored["inventory"]["controls_digest"] = "e" * 64
    assert not recovery_proof.check_proof(item, site, "restore")[0]
    item = site["checks"]["rollback"]
    item["observation"]["snapshots"][0]["inventory"]["controls_digest"] = "e" * 64
    assert not recovery_proof.check_proof(item, site, "rollback")[0]


def test_lost_rows_reveal_a_deficit_without_certifying_an_unverified_gap(site):
    item = site["checks"]["restore"]
    item["observation"]["snapshots"][-1]["inventory"]["entries"] -= 1
    ok, measured, _ = recovery_proof.check_proof(item, site, "restore")
    assert not ok and measured["entry_deficit"] == 1 and "missing_entries" not in measured


def test_restore_rounds_data_gap_up_and_never_promotes_a_local_drill(site):
    item = site["checks"]["restore"]
    proof = item["observation"]
    proof["backup_ms"] -= 1
    assert not recovery_proof.check_proof(item, site, "restore")[0]
    item["gap_seconds"] = 1
    assert recovery_proof.check_proof(item, site, "restore")[0]
    before, after = proof["snapshots"]
    before["mode"] = after["mode"] = "rehearsal"
    ok, measured, _ = recovery_proof.Observation.model_validate(proof).compare()
    assert ok and measured["cross_host"] == 0
    assert recovery_proof.check_proof(item, site, "restore") is None


def test_target_uses_persistent_host_inventory_and_never_a_container_name(site, monkeypatch):
    workspace = site["workspace_id"]
    monkeypatch.delenv("FD_EXCHANGE_HOST_ID", raising=False)
    for invalid in ("", workspace, "00000000-0000-0000-0000-000000000000"):
        monkeypatch.setenv("FD_EXCHANGE_HOST_ID", invalid)
        with pytest.raises(ValueError):
            recovery_probe._host_pin("target", workspace)
    host = str(uuid4())
    monkeypatch.setenv("FD_EXCHANGE_HOST_ID", host)
    pin = recovery_probe._host_pin("target", workspace)
    monkeypatch.setenv("HOSTNAME", "new-container")
    monkeypatch.setenv("FD_EXCHANGE_HOST_ID", host.upper())
    assert recovery_probe._host_pin("target", workspace) == pin and host not in pin
    assert recovery_probe._host_pin("target", str(uuid4())) != pin
    monkeypatch.setenv("FD_EXCHANGE_HOST_ID", str(uuid4()))
    assert recovery_probe._host_pin("target", workspace) != pin


async def _pin(venue, url, monkeypatch):
    await submit(venue, order())
    db = venue.app.state.db
    async with db.engine.connect() as conn:
        workspace = await conn.scalar(text("SELECT workspace_id FROM exchange_venue WHERE id=1"))
    monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(workspace))
    monkeypatch.setenv("FD_EXCHANGE_TARGET", "probe-test")
    monkeypatch.setenv("FD_EXCHANGE_RELEASE", "a" * 40)
    monkeypatch.setenv("PAPER_DATABASE_URL", url)
    return db


async def test_frozen_bundle_rejects_rewritten_trade_ledger_and_cash_without_printing_data(
    venue, exchange_database_url, monkeypatch, tmp_path, capsys,
):
    db = await _pin(venue, exchange_database_url, monkeypatch)
    original = await recovery_probe.snapshot()
    assert original.mode == "rehearsal" and original.failures == original.unresolved == 0
    assert original.inventory.orders == 1 and original.inventory.entries > 0 and original.inventory.wallets == 1
    output = tmp_path / "frozen.json"
    args = ["snapshot", "--report", str(output)]
    assert await asyncio.to_thread(recovery_probe.main, args) == 0
    assert await asyncio.to_thread(recovery_probe.main, args) == 2
    saved = recovery_proof.Snapshot.model_validate_json(output.read_bytes())
    assert saved.inventory == original.inventory
    async with db.engine.begin() as conn:
        private = await conn.scalar(text("SELECT user_id FROM exchange_wallets"))
        await conn.execute(text("UPDATE exchange_trades SET checked_at=checked_at+1"))
    assert str(private) not in saved.model_dump_json() and str(private) not in capsys.readouterr().out
    changed = await recovery_probe.snapshot()
    assert changed.inventory.orders == original.inventory.orders
    assert changed.inventory.orders_digest != original.inventory.orders_digest
    async with db.engine.begin() as conn:
        await conn.execute(text("UPDATE exchange_entries SET occurred_at=occurred_at+1"))
        await conn.execute(text("UPDATE exchange_wallets SET available=available+1"))
    damaged = await recovery_probe.snapshot()
    assert damaged.inventory.entries == original.inventory.entries
    assert damaged.inventory.ledger_digest != original.inventory.ledger_digest
    assert damaged.inventory.funds_digest != original.inventory.funds_digest and damaged.failures == 1


async def test_probe_reads_native_pre_trial_schema_but_cannot_admit_it_as_trial(
    venue, exchange_database_url, monkeypatch,
):
    db = await _pin(venue, exchange_database_url, monkeypatch)
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_84_mobile")
        await conn.execute(text("DROP TABLE exchange_trial_challenges"))
        await conn.execute(text("ALTER TABLE exchange_venue DROP COLUMN trial_mode"))
    assert (await recovery_probe.snapshot()).revision == "venue_84_mobile"
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    with pytest.raises(RuntimeError, match="trial mode mismatch"):
        await recovery_probe.snapshot()


async def test_probe_rejects_busy_venue_wrong_workspace_and_wrong_connection(venue, exchange_database_url, monkeypatch):
    db = await _pin(venue, exchange_database_url, monkeypatch)
    async with db.engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LEADER})
        with pytest.raises(RuntimeError, match="Stop"):
            await recovery_probe.snapshot()
    with pytest.raises(RuntimeError, match="source mismatch"):
        await recovery_probe.snapshot("public")
    monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(uuid4()))
    with pytest.raises(RuntimeError, match="workspace mismatch"):
        await recovery_probe.snapshot()
    monkeypatch.setenv("PAPER_DATABASE_URL", "postgresql+asyncpg://invalid.example:5432/paper_trading_local")
    with pytest.raises(ValueError, match="loopback"):
        await recovery_probe.snapshot()


async def test_local_restore_holds_remain_blocking_without_contacting_a_venue(
    venue, exchange_database_url, monkeypatch,
):
    db = await _pin(venue, exchange_database_url, monkeypatch)
    async with db.engine.begin() as conn:
        await conn.execute(text("""
            INSERT INTO exchange_work.recovery
            SELECT user_id, 'synthetic', gen_random_uuid(), 1, ARRAY[gen_random_uuid()], 0, 2
            FROM exchange_wallets
        """))
    observed = await recovery_probe.snapshot()
    assert observed.unresolved == 3


async def test_inventory_checks_local_limits_and_strategy_state_independently(
    venue, exchange_database_url, monkeypatch,
):
    from test_exchange_strategy_versions import candidate, shadow, start

    db = await _pin(venue, exchange_database_url, monkeypatch)
    path = await start(venue)
    await candidate(venue, path)
    await shadow(venue, path)
    async with db.engine.begin() as conn:
        await conn.execute(text("""
            INSERT INTO exchange_discipline(user_id,version,max_loss,cooldown_until)
            SELECT user_id,1,50,1234 FROM exchange_wallets
        """))
    before = (await recovery_probe.snapshot()).inventory
    for change in ("UPDATE exchange_discipline SET max_loss=NULL",
                   "UPDATE exchange_discipline SET cooldown_until=NULL",
                   "UPDATE exchange_strategy_versions SET created_at=created_at+1",
                   "UPDATE exchange_strategy_decisions SET bar_end=bar_end+1",
                   "UPDATE exchange_strategy_actions SET at=at+1"):
        async with db.engine.begin() as conn:
            assert (await conn.execute(text(change))).rowcount
        after = (await recovery_probe.snapshot()).inventory
        assert before.funds_digest == after.funds_digest
        assert before.ledger_digest == after.ledger_digest and before.orders_digest == after.orders_digest
        if "discipline" in change:
            assert before.controls_digest != after.controls_digest
        else:
            assert before.strategies_digest != after.strategies_digest
        before = after


async def test_inventory_distinguishes_expected_restore_revocation_from_control_drift(
    venue, exchange_database_url, monkeypatch,
):
    db = await _pin(venue, exchange_database_url, monkeypatch)
    async with db.engine.begin() as conn:
        await conn.execute(text("""
            INSERT INTO exchange_venue_controls(owner,binding,permit,keys_version,keys_checked_at,epoch,halted)
            SELECT user_id,'synthetic','prior','prior',1,gen_random_uuid(),false FROM exchange_wallets
        """))
        await conn.execute(text("""
            INSERT INTO exchange_venue_plans(id,owner,binding,source_id,epoch,kind,symbol,status,budget,used,cursor)
            SELECT gen_random_uuid(),owner,binding,gen_random_uuid(),epoch,'spot','BTCUSDT','active',50,0,0
            FROM exchange_venue_controls
        """))
    before = (await recovery_probe.snapshot()).inventory
    assert before.sealed_controls_digest != before.controls_digest
    async with db.engine.begin() as conn:
        await conn.execute(text("UPDATE exchange_venue_controls SET permit=NULL, keys_version=NULL, keys_checked_at=NULL"))
        await conn.execute(text("UPDATE exchange_venue_plans SET status='paused'"))
    restored = (await recovery_probe.snapshot()).inventory
    assert before.sealed_controls_digest == restored.controls_digest == restored.sealed_controls_digest
    async with db.engine.begin() as conn:
        await conn.execute(text("UPDATE exchange_venue_plans SET cursor=1"))
    assert (await recovery_probe.snapshot()).inventory.controls_digest != restored.controls_digest


@pytest.mark.parametrize("previous", recovery_proof.SUPPORTED[:-1])
async def test_actual_schema_roundtrip_preserves_frozen_inventory(venue, exchange_database_url, monkeypatch, previous):
    db = await _pin(venue, exchange_database_url, monkeypatch)
    captures = []
    for old in (True, False, True, False):
        monkeypatch.setenv("FD_EXCHANGE_RELEASE", ("a" if old else "b") * 40)
        async with db.engine.begin() as conn:
            if old:
                await migrate.rollback(conn, "local_synthetic", previous)
            else:
                await migrate.migrate(conn, "local_synthetic")
        captures.append(await recovery_probe.snapshot())
    proof = recovery_proof.Observation(operation="rollback", snapshots=captures)
    ok, measured, _ = proof.compare()
    assert ok and measured["duration_ms"] > 0 and measured["errors"] == 0


@pytest.mark.parametrize("key", ["restore", "rollback"])
def test_compare_cli_is_offline_exclusive_and_never_logs_private_evidence(site, tmp_path, key, monkeypatch, capsys):
    monkeypatch.delenv("PAPER_DATABASE_URL", raising=False)
    item = site["checks"][key]
    observation = item["observation"]
    report = tmp_path / "report.json"
    args = [key, "--report", str(report)]
    if key == "restore":
        args += ["--backup-ms", str(observation["backup_ms"]), "--failure-ms", str(observation["failure_ms"])]
    for index, row in enumerate(observation["snapshots"]):
        path = tmp_path / f"{index}.json"
        path.write_text(json.dumps(row), encoding="utf-8")
        args.append(str(path))
    assert recovery_probe.main(args) == 0
    item["observation"] = json.loads(report.read_bytes())
    assert recovery_proof.check_proof(item, site, key)[0]
    original = report.read_bytes()
    assert recovery_probe.main(args) == 2
    assert report.read_bytes() == original
    assert site["workspace_id"] not in capsys.readouterr().out
    path.write_text('{"version":"7.5","version":"7.5"}', encoding="utf-8")
    args[2] = str(tmp_path / "missing.json")
    assert recovery_probe.main(args) == 2 and not (tmp_path / "missing.json").exists()


@pytest.mark.parametrize("key", ["restore", "rollback"])
def test_identical_blocked_days_prevent_release_and_old_inventory_requires_recapture(site, key):
    item = site["checks"][key]
    for row in item["observation"]["snapshots"]:
        row["inventory"]["blocked_days"] = 1
    ok, metrics, _ = recovery_proof.check_proof(item, site, key)
    assert not ok and metrics["blocked_days"] == 1 and metrics["unresolved"] == metrics["days_changed"] == 0
    del row["inventory"]["days_digest"]
    assert recovery_proof.check_proof(item, site, key) is None


async def test_day_gate_and_command_withdrawal_drift_are_visible_in_frozen_snapshot(
    venue, exchange_database_url, monkeypatch, tmp_path,
):
    from fd_paper_trading.paper_exchange.command_receipts import ClosedCommand
    from fd_paper_trading.paper_exchange.venue_models import VenueDay

    db = await _pin(venue, exchange_database_url, monkeypatch)
    original = (await recovery_probe.snapshot()).inventory
    async with db.session_factory.begin() as session:
        owner = await session.scalar(text("SELECT user_id FROM exchange_wallets"))
        session.add(VenueDay(owner=owner, binding="synthetic", day=10, opened_at=100, through=120,
                             opening={}, closing={}, lines=[], points=[], gaps=[{"asset": "BTC"}],
                             count=0, blocked=True, issues=["gap"]))
    blocked = (await recovery_probe.snapshot()).inventory
    assert blocked.days_digest != original.days_digest and blocked.blocked_days == 1
    assert await asyncio.to_thread(recovery_probe.main, ["snapshot", "--report", str(tmp_path / "blocked")]) == 2
    async with db.session_factory.begin() as session:
        day = await session.get(VenueDay, (owner, "synthetic", 10))
        day.issues = ["another_gap"]
    changed = (await recovery_probe.snapshot()).inventory
    assert changed.days_digest != blocked.days_digest and changed.blocked_days == 1
    async with db.session_factory.begin() as session:
        day = await session.get(VenueDay, (owner, "synthetic", 10))
        day.blocked, day.issues, day.gaps = False, [], []
    released = (await recovery_probe.snapshot()).inventory
    assert released.days_digest != changed.days_digest and released.blocked_days == 0
    async with db.session_factory.begin() as session:
        session.add(ClosedCommand(user_id=owner, request_id=uuid4()))
    withdrawn = (await recovery_probe.snapshot()).inventory
    assert withdrawn.controls_digest != released.controls_digest
    assert withdrawn.sealed_controls_digest != released.sealed_controls_digest
