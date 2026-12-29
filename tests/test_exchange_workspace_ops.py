"""Exercise operator identity checks on disposable databases and a simulated psql."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import database_backup as backup
from fd_paper_trading.paper_exchange import migrate, observer, ops_cli
from fd_paper_trading.paper_exchange.ops_identity import VENUE_IDENTITY
from fd_paper_trading.persistence.base import create_database

SOURCE = "local_synthetic"
PIN = "FD_EXCHANGE_WORKSPACE_ID"


@pytest.fixture
async def database(exchange_database_url):
    db = create_database(exchange_database_url)
    try:
        yield db
    finally:
        await db.engine.dispose()


async def test_observer_and_soak_never_credit_a_different_workspace(database, monkeypatch, tmp_path):
    async with database.engine.connect() as conn:
        actual = str(await conn.scalar(text("SELECT workspace_id FROM exchange_venue")))
    monkeypatch.setenv(PIN, actual)
    view = await observer.poll(database, SOURCE, include_leader=True)
    assert "database" not in view["alerts"] and "worker" in view["alerts"] and view["workers"] == 0
    other = str(uuid4())
    monkeypatch.setenv(PIN, other)
    assert await observer.poll(database, SOURCE) == {"alerts": ["database"]}
    path = tmp_path / "soak.json"
    args = SimpleNamespace(operation="soak", target="test", release="test", report=path,
                           duration_seconds=0, interval_seconds=1)
    assert await ops_cli.run(database, SOURCE, args) == 2
    raw = path.read_text(encoding="utf-8")
    report = json.loads(raw)
    assert report["summary"]["verified_samples"] == 0 and report["alert_samples"]["database"] == 1
    assert actual not in raw and other not in raw


async def test_restore_audit_and_status_require_identity_even_after_rollback(
    database, exchange_database_url, monkeypatch,
):
    status = SimpleNamespace(operation="status")
    async with database.engine.begin() as conn:
        actual = str(await conn.scalar(text("SELECT workspace_id FROM exchange_venue")))
        await migrate.migrate(conn, SOURCE, "venue_651_operations")
    monkeypatch.setenv(PIN, actual)
    assert await ops_cli.run(database, SOURCE, status) == 0
    assert (await backup.audit_restored(exchange_database_url, SOURCE))["wallets"] == 0
    monkeypatch.setenv(PIN, str(uuid4()))
    with pytest.raises(RuntimeError, match="workspace mismatch"):
        await ops_cli.run(database, SOURCE, status)
    with pytest.raises(backup.BackupError, match="workspace mismatch"):
        await backup.audit_restored(exchange_database_url, SOURCE)

    # Model an actual pre-V7.0 archive, not a downgrade retaining the new column.
    async with database.engine.begin() as conn:
        await conn.execute(text("ALTER TABLE exchange_venue DROP COLUMN workspace_id"))
    with pytest.raises(backup.BackupError, match="Missing practice workspace"):
        await backup.audit_restored(exchange_database_url, SOURCE)
    assert await observer.poll(database, SOURCE) == {"alerts": ["database"]}
    monkeypatch.delenv(PIN)
    assert (await backup.audit_restored(exchange_database_url, SOURCE))["wallets"] == 0
    assert await ops_cli.run(database, SOURCE, status) == 0
    view = await observer.poll(database, SOURCE, include_leader=True)
    assert "database" not in view["alerts"] and "worker" in view["alerts"] and view["workers"] == 0


def test_offline_activation_checks_target_and_stage_before_swap(monkeypatch):
    pin = str(uuid4())
    monkeypatch.setenv(PIN, pin)
    target = backup.Instance("test", SOURCE, app_port=None)
    current = {"source": SOURCE, "workspace_id": str(uuid4())}
    stage = {"source": SOURCE, "workspace_id": str(uuid4())}
    calls = []

    def docker(*args, **kwargs):
        calls.append(args[-1])
        if "pg_restore" in args:
            return b""
        sql = args[-1]
        if sql == VENUE_IDENTITY:
            db = args[args.index("-d") + 1]
            return json.dumps(current if db == backup.DATABASE else stage).encode()
        if "pg_stat_activity" in sql:
            return b"0"
        if sql.startswith("CREATE DATABASE"):
            return b""
        pytest.fail("Unexpected database operation after identity mismatch")

    monkeypatch.setattr(backup, "_docker", docker)
    with pytest.raises(backup.BackupError, match="workspace mismatch"):
        target.activate(b"test")
    assert calls == [VENUE_IDENTITY]
    current["workspace_id"] = pin
    for archive in (stage.copy(), {"source": SOURCE}):
        stage = archive
        with pytest.raises(backup.BackupError, match="Activation did not complete") as error:
            target.activate(b"test")
        assert isinstance(error.value.__cause__, backup.BackupError)
        assert "workspace" in str(error.value.__cause__)
        assert calls[-1] == VENUE_IDENTITY
    monkeypatch.delenv(PIN)
    target.require_source("legacy")
