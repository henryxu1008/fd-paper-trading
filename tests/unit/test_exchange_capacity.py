"""Negative controls for the offline drill, independent of the Docker smoke test."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from fd_paper_trading.config import Settings


def test_paper_pool_reuses_burst_connections_without_overriding_config(monkeypatch):
    for name in ("DB_POOL_SIZE", "DB_MAX_OVERFLOW"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    base = Settings(_env_file=None)
    venue = base.for_paper_exchange()
    assert (base.db_pool_size, base.db_max_overflow) == (10, 20)
    assert (venue.db_pool_size, venue.db_max_overflow) == (30, 0)
    for overrides in (dict(db_pool_size=5), dict(db_max_overflow=0), dict(db_pool_size=4, db_max_overflow=2)):
        configured = Settings(_env_file=None, **overrides)
        assert configured.for_paper_exchange() is configured


@pytest.fixture
def capacity(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import exchange_capacity

    return exchange_capacity


@pytest.fixture
def measurements(capacity):
    return dict(
        active=4, duration_seconds=6,
        http=dict(peak_clients=4, peak_server_order_requests=4, errors=0,
                  latency={k: {"count": 4 if k == "cancel" else 8}
                           for k in ("place", "lookup", "replay", "cancel", "portfolio")}),
        market=dict(subscriptions=8, min_frames=6, min_updates=3, max_stall_ms=2000),
        ledger=dict(wallets=8, command_effects=12, duplicates=0, differences=0),
        sql=dict(statements=274),
    )


@pytest.mark.parametrize(("path", "bad"), [
    ("active", 3), ("duration_seconds", 5.9), ("http.peak_clients", 3),
    ("http.peak_server_order_requests", 2), ("http.errors", 1),
    ("http.latency.cancel.count", 3), ("http.latency.replay.count", 7),
    ("market.subscriptions", 7), ("market.min_frames", 1), ("market.min_updates", 0), ("market.max_stall_ms", 15000),
    ("ledger.wallets", 7), ("ledger.command_effects", 13), ("ledger.duplicates", 1),
    ("ledger.differences", 1), ("sql.statements", 305), ("sql.statements", 0),
])
def test_partial_or_invalid_measurements_are_not_baselines(capacity, measurements, path, bad):
    profile = capacity.PROFILES["smoke"]
    capacity.validate(profile, measurements)
    *keys, field = path.split(".")
    target = measurements
    for key in keys:
        target = target[key]
    target[field] = bad
    with pytest.raises(RuntimeError):
        capacity.validate(profile, measurements)


def test_budget_and_percentiles(capacity):
    from capacity_workload import distribution

    assert distribution(list(range(100, 0, -1))) == {"count": 100, "p50_ms": 50, "p95_ms": 95, "p99_ms": 99}
    p = capacity.PROFILES["soak"]
    assert (p.enrolled, p.active, p.streams, p.period_seconds * p.rounds) == (1000, 100, 500, 1800)


def test_frame_validation_keys_on_all_received_bytes_and_includes_the_final_stall(capacity):
    valid = '{"market":{"time":10}}'
    capacity.public_tick.cache_clear()
    assert capacity.public_tick(valid) == capacity.public_tick(valid) == 10
    assert capacity.public_tick.cache_info().hits == 1
    with pytest.raises(RuntimeError, match="unexpected public frame"):
        capacity.public_tick('{"market":{"time":10},"account":{}}')
    sub = capacity.Subscription()
    sub.max_stall, sub.updated = 3, 100
    assert sub.stall(115) == 15


def test_reconcile_owner_request_order_and_sequence_even_if_totals_match(capacity):
    from capacity_workload import Participant, verify_entries

    first, second = Participant(uuid4()), Participant(uuid4())
    people = [first, second]
    key = uuid4()  # request IDs are scoped to the owner
    for person in people:
        person.record({"request_id": str(key)},
                      dict(event="BUY", replayed=False, id=str(uuid4()), sequence=2), "BUY")
    a, b = [(person.uid, key, *person.effects[key]) for person in people]
    assert verify_entries(people, [a, b]) == {"command_effects": 2, "duplicates": 0}
    for wrong in ([a], [a, b, a], [a, a], [a, (b[0], *a[1:])], [a, (*b[:-1], 3)],
                  [a, (b[0], key, "CANCEL", *b[3:])]):
        with pytest.raises(RuntimeError):
            verify_entries(people, wrong)


def test_cli_has_no_remote_target_or_credentials(capacity, monkeypatch):
    for arg in ("--url", "--database-url", "--host", "--token", "--venue"):
        monkeypatch.setattr("sys.argv", ["probe", arg, "unused"])
        with pytest.raises(SystemExit) as error:
            capacity.main()
        assert error.value.code == 2


def test_startup_failure_invalidates_previous_report(capacity, tmp_path, monkeypatch):
    import json

    report = tmp_path / "result.json"
    report.write_text('{"status":"passed"}', encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["probe", "--report", str(report)])
    monkeypatch.setattr(capacity, "os", SimpleNamespace(environ={}))

    def stop():
        raise RuntimeError("no Docker")

    monkeypatch.setattr(capacity, "pin_local_docker", stop)
    with pytest.raises(RuntimeError, match="no Docker"):
        capacity.main()
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "incomplete"


def test_soak_needs_full_server_overlap_and_sustained_cadence(capacity, measurements):
    p = capacity.PROFILES["soak"]
    measurements.update(active=100, duration_seconds=1800, late_rounds=0)
    measurements["market"].update(subscriptions=500, min_frames=1700, min_updates=850)
    measurements["ledger"].update(wallets=1000, command_effects=9000)
    http = measurements["http"]
    http.update(peak_clients=100, peak_server_order_requests=100)
    for key, bucket in http["latency"].items():
        bucket["count"] = 3000 if key == "cancel" else 6000
    capacity.validate(p, measurements)
    for actual in (2, 99):
        http.update(peak_server_order_requests=actual)
        with pytest.raises(RuntimeError, match="concurrency"):
            capacity.validate(p, measurements)
    http.update(peak_server_order_requests=100)
    with pytest.raises(RuntimeError, match="cadence"):
        capacity.validate(p, dict(measurements, late_rounds=1))
    with pytest.raises(RuntimeError, match="cadence"):
        capacity.validate(p, dict(measurements, duration_seconds=3600))
