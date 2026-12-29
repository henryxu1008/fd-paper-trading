"""Offline observations use a disposable venue and never issue an order."""
import asyncio
import json
import math

import pytest
from prometheus_client import CollectorRegistry, generate_latest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import observer, ops_cli, site_review, soak
from fd_paper_trading.paper_exchange.observation_windows import complete, schedule
from fd_paper_trading.persistence import base
from test_paper_exchange import venue


def bind(monkeypatch):
    monkeypatch.setenv("FD_EXCHANGE_TARGET", "practice-a")
    monkeypatch.setenv("FD_EXCHANGE_RELEASE", "a" * 40)


async def test_soak_reads_only_the_current_venue_in_read_only_snapshots(
    venue, exchange_database_url, monkeypatch, tmp_path, capsys,
):
    bind(monkeypatch)
    # Only the fixture's temporary clone is added to the normal DB guard.
    monkeypatch.setattr(ops_cli, "is_local_paper_database", base.is_local_paper_database)
    monkeypatch.setenv("PAPER_DATABASE_URL", exchange_database_url)
    summary = observer.summary
    reads = []

    async def checked(db, **kwargs):
        reads.append(await db.scalar(text("SHOW transaction_read_only")))
        return await summary(db, **kwargs)

    monkeypatch.setattr(observer, "summary", checked)
    runtime = venue.app.state.exchange_runtime
    path = tmp_path / "soak.json"
    # Establish the real API lock and one worker heartbeat. No concurrent
    # application jobs should be needed for these read-only probes.
    await runtime.wait_for_leadership()
    try:
        await venue.app.state.exchange_accounting.sweep()
        args = ["soak", "--duration-seconds", "1", "--report", str(path)]
        assert await asyncio.to_thread(ops_cli.main, args) == 0
        report = json.loads(path.read_text())
        assert report["target"] == "practice-a" and report["release"] == "a" * 40
        assert report["scope"] == "observation" and report["source"] == "local_synthetic"
        assert report["ended"] == "duration" and "passed" not in report
        assert report["summary"]["samples"] == len(reads) >= 2 and set(reads) == {"on"}
        assert report["summary"]["duration_seconds"] >= 1
        assert report["summary"]["max_gap_seconds"] >= 1
        assert report["summary"]["errors"] == 0
        assert report["windows"][0]["samples"] == 2 and report["plan_digest"] == ""
        site = dict(version=site_review.VERSION, workspace_id=report["workspace_id"], target="practice-a", release="a" * 40, source="local_synthetic")
        record = dict(observation=report, at=report["at"])
        assert site_review.soak(record, site) == (False, report["summary"], report["at"])
        assert "leader" not in report and "leader" not in report["summary"]
        assert "postgres" not in capsys.readouterr().out + str(report)
        # Changing the CLI environment cannot relabel the elected service.
        monkeypatch.setenv("FD_EXCHANGE_TARGET", "practice-b")
        wrong_target = tmp_path / "wrong-target.json"
        assert await asyncio.to_thread(ops_cli.main, [*args[:-1], str(wrong_target)]) == 2
        switched = json.loads(wrong_target.read_text())
        assert switched["summary"]["verified_samples"] == 0
        assert switched["alert_samples"]["identity_mismatch"] == switched["summary"]["samples"]
        assert "practice-a" not in str(switched)
        # An incorrect source must not count as an observation of this venue.
        other = tmp_path / "wrong.json"
        assert await asyncio.to_thread(ops_cli.main, [*args[:-1], str(other), "--public-quotes"]) == 2
        mismatch = json.loads(other.read_text())
        assert mismatch["summary"]["errors"] == mismatch["alert_samples"]["database"] >= 2
    finally:
        await runtime.stop()


def test_sampling_distinguishes_failed_work_leadership_and_lost_counter_history():
    series = soak.Samples("practice-a", "a" * 40)
    view = dict(workers=1, unverified_workers=0, leader=130001, depth=7, oldest=3, processed=980, failed=25, alerts=[],
                target="practice-a", release="a" * 40, due=20, unqueued=13, overdue=15)
    series.record(view, 0, 100)
    series.record(dict(view, depth=4, processed=989, failed=26), 5.1, 105.1)
    series.record(dict(alerts=["database"]), 11, 111)
    series.record(dict(view, leader=130002, processed=995, failed=26, alerts=["recovery", "queue"]), 18, 118)
    series.record(dict(view, leader=130002, processed=0, failed=0), 23.2, 123.2)
    series.record(dict(view, leader=130002, processed=3, failed=0), 28, 128)
    assert series.summary == dict(duration_seconds=28, samples=6, max_gap_seconds=7, errors=4,
                                  processed_checks=18, failed_checks=1, leader_changes=1,
                                  peak_depth=7, oldest_seconds=3, peak_due=20, peak_unqueued=13,
                                  max_overdue_seconds=15, verified_samples=5, identity_changes=0, min_workers=1, max_workers=1)
    assert series.counts["database"] == series.counts["recovery"] == series.counts["queue"] == 1
    assert series.counts["check_failed"] == series.counts["counter_reset"] == 1
    assert series.changes[-1] == dict(elapsed_seconds=28, alerts=())
    # Sleep or a wall clock jump does not falsely extend monotonic coverage.
    series.record(view, 33, 200)
    assert series.summary["duration_seconds"] == 33 and series.summary["max_gap_seconds"] == 72
    assert series.counts["clock"] == 1


def test_soak_checks_every_identity_including_same_leader_build_switch():
    series = soak.Samples("practice-a", "a" * 40)
    view = dict(workers=1, unverified_workers=0, leader=1, target="practice-a", release="a" * 40, depth=0, oldest=0, processed=1,
                failed=0, alerts=[], due=0, unqueued=0, overdue=0)
    series.record(view, 0, 100)
    series.record(dict(view, target="private-b"), 5, 105)
    series.record(dict(view, release="b" * 40), 10, 110)
    series.record(dict(view, release=None), 15, 115)
    series.record(dict(view, leader=2), 20, 120)
    assert series.summary["verified_samples"] == 2 and series.summary["errors"] == 3
    assert series.summary["identity_changes"] == 3 and series.summary["leader_changes"] == 1
    assert series.counts["identity_missing"] == 1 and series.counts["identity_mismatch"] == 2
    assert "private-b" not in str(series.changes)


async def test_interruption_preserves_redacted_incomplete_evidence_without_overwriting(monkeypatch, tmp_path):
    path = tmp_path / "partial.json"
    started = asyncio.Event()

    async def sample(*args, **kwargs):
        started.set()
        return dict(alerts=["database", "private"], leader=1234567, detail="private")

    monkeypatch.setattr(observer, "poll", sample)
    settings = dict(target="practice-a", release="a" * 40, path=path, duration=300, interval=5)
    task = asyncio.create_task(soak.observe(None, "local_synthetic", **settings))
    await asyncio.wait_for(started.wait(), 5)
    partial = json.loads(path.read_text())
    assert partial["ended"] == "running" and partial["summary"]["samples"] == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    saved = path.read_text()
    report = json.loads(saved)
    assert report["ended"] == "interrupted" and report["summary"]["errors"] == 1
    assert "1234567" not in saved and "private" not in saved
    with pytest.raises(FileExistsError):
        await soak.observe(None, "local_synthetic", **settings)
    assert path.read_text() == saved


def test_sampling_bounds_repeated_alerts():
    series = soak.Samples("practice-a", "a" * 40)
    for i in range(100):
        series.record(dict(alerts=["database"] if i % 2 else ["database", "scheduler"]), i, i)
    assert len(series.changes) == 64 and series.omitted == 36
    assert series.summary["errors"] == 100 and series.counts["scheduler"] == 50


def test_prometheus_distinguishes_observer_liveness_worker_count_and_successful_reads(monkeypatch):
    registry = CollectorRegistry()
    metrics = observer.ServiceMetrics(registry)
    monkeypatch.setattr(observer.time, "time", lambda: 100)
    metrics.record(dict(alerts=["worker"], workers=3, unverified_workers=1, target="private-label"))
    assert registry.get_sample_value("paper_active_workers") == 3
    assert registry.get_sample_value("paper_unverified_workers") == 1
    monkeypatch.setattr(observer.time, "time", lambda: 105)
    metrics.record({"alerts": ["database"]})
    assert math.isnan(registry.get_sample_value("paper_active_workers"))
    assert math.isnan(registry.get_sample_value("paper_unverified_workers"))
    assert registry.get_sample_value("paper_service_read_seconds") == 100
    assert registry.get_sample_value("paper_service_poll_seconds") == 105
    assert b"private-label" not in generate_latest(registry)


def snapshot(**fields):
    return dict(dict(workers=1, unverified_workers=0, leader=12, depth=0, oldest=0, processed=1,
                     failed=0, alerts=[], target="test", release="a" * 40, workspace_id="ws",
                     due=0, unqueued=0, overdue=0), **fields)


def test_window_boundary_carries_missing_time_failed_work_and_leader_change():
    series = soak.Samples("test", "a" * 40, duration=7200, interval=5)
    for t in range(0, 3601, 5):
        series.record(snapshot(), t, t, due=t)
    series.record(snapshot(leader=17, processed=5, failed=1), 3620, 3620, due=3605)
    before, after = series.windows
    assert before["processed_checks"] == 0 and before["leader_changes"] == 0
    assert after["processed_checks"] == 4 and after["leader_changes"] == 1
    assert after["failed_checks"] == after["errors"] == 1
    assert after["max_gap_seconds"] == 20 and after["max_lag_ms"] == 15000
    assert series.summary["failed_checks"] == 1


def test_clock_drift_is_checked_against_start_as_well_as_each_poll():
    series = soak.Samples("test", "a" * 40, duration=20, interval=5)
    for t in (0, 5, 10, 15, 20):
        series.record(snapshot(), t, 100 + t * 1.2, due=t)
    assert series.counts["clock"] == 2 and series.summary["errors"] == 2


@pytest.mark.parametrize(("duration", "interval"), [(63, 5), (3601, 7), (7200, 11), (86400, 5), (86401, 13)])
def test_generated_windows_preserve_the_final_partial_slot_and_are_bounded(duration, interval):
    series = soak.Samples("test", "a" * 40, duration=duration, interval=interval)
    for t in [*range(0, duration, interval), duration]:
        now = t + (.23 if t else 0)
        series.record(snapshot(), now, now, due=t)
    assert complete(duration, interval, series.windows, series.summary)
    assert series.summary["samples"] == 1 + math.ceil(duration / interval)
    assert series.windows[-1]["last_ms"] >= duration * 1000
    assert len(series.windows) <= 24
    plan = list(schedule(30 * 86400, 1))
    assert len(plan) == 24 and sum(w["scheduled"] for w in plan) == 2592001


async def test_missing_intermediate_poll_blocks_cli_even_without_a_database_alarm(monkeypatch, tmp_path):
    # Model a slow poll without waiting or replacing the event loop itself.
    from types import SimpleNamespace

    clock = iter([0, 0, 4.99, 5, 11, 11, 15, 15])
    loop = SimpleNamespace(time=lambda: next(clock))

    async def delay(_seconds):
        return None

    async def poll(*args, **kwargs):
        monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", "b" * 64)
        return snapshot()

    monkeypatch.setenv("FD_EXCHANGE_PLAN_DIGEST", "a" * 64)
    monkeypatch.setattr(soak, "asyncio", SimpleNamespace(get_running_loop=lambda: loop, sleep=delay))
    monkeypatch.setattr(soak, "time", SimpleNamespace(time=iter([0, 0, 0, 11, 15, 15]).__next__))
    monkeypatch.setattr(observer, "poll", poll)
    path = tmp_path / "skipped.json"
    assert await soak.observe(None, "local_synthetic", target="test", release="a" * 40,
                              duration=15, interval=5, path=path) == 2
    proof = json.loads(path.read_bytes())
    assert proof["plan_digest"] == "a" * 64
    assert proof["summary"]["errors"] == 0 and proof["summary"]["max_gap_seconds"] == 11
    assert proof["summary"]["samples"] == 3 and proof["windows"][0]["scheduled"] == 4


def test_soak_requires_a_bound_target_and_valid_sampling_options(monkeypatch, tmp_path):
    monkeypatch.setenv("PAPER_DATABASE_URL", "postgresql+asyncpg://127.0.0.1:1/paper_trading_local")
    monkeypatch.delenv("FD_EXCHANGE_TARGET", raising=False)
    monkeypatch.delenv("FD_EXCHANGE_RELEASE", raising=False)
    path = tmp_path / "report"
    args = ["soak", "--report", str(path)]
    with pytest.raises(SystemExit, match="2"):
        ops_cli.main(args)
    bind(monkeypatch)
    for flags in (["--once"], ["--confirm-rollback"], ["--metrics-port", "8000"],
                  ["--duration-seconds", "0"], ["--duration-seconds", "2592001"],
                  ["--interval-seconds", "61"], ["--duration-seconds", "2", "--interval-seconds", "3"]):
        with pytest.raises(SystemExit, match="2"):
            ops_cli.main(args + flags)
    with pytest.raises(SystemExit, match="2"):
        ops_cli.main(["observe", "--report", str(path)])
    assert not path.exists()


async def test_interleaved_builds_legacy_worker_expiry_and_return(venue, monkeypatch):
    from uuid import uuid4

    from fd_paper_trading.paper_exchange import supervision

    bind(monkeypatch)
    state = venue.app.state
    runtime = state.exchange_runtime
    state.accounting_worker = True
    await runtime.wait_for_leadership()
    old, current = uuid4(), uuid4()

    async def report():
        async with state.db.session_factory() as db:
            return await supervision.summary(db, include_leader=True)

    try:
        monkeypatch.setenv("FD_EXCHANGE_RELEASE", "b" * 40)
        await supervision.worker_pulse(state, old, 0, 0, None)
        bind(monkeypatch)
        await supervision.worker_pulse(state, current, 0, 0, None)
        mixed = await report()
        assert mixed["workers"] == 2 and mixed["unverified_workers"] == 1 and "worker" in mixed["alerts"]
        series = soak.Samples("practice-a", "a" * 40)
        series.record(mixed, 0, 100)
        assert series.summary["verified_samples"] == 0 and series.counts["identity_mismatch"] == 1
        async with state.db.session_factory.begin() as db:
            await db.execute(text("UPDATE exchange_work.worker_instances SET seen=now()-interval '32 seconds' "
                                  "WHERE instance=:worker"), {"worker": old})
        live = await report()
        assert live["workers"] == 1 and live["unverified_workers"] == 0 and "worker" not in live["alerts"]
        series.record(live, 5, 105)
        assert series.summary["min_workers"] == 1 and series.summary["max_workers"] == 2
        # This is the pre-upgrade heartbeat. It carries no build at all.
        async with state.db.session_factory.begin() as db:
            await db.execute(text("""
                INSERT INTO exchange_work.pulse(service,lease,seen,healthy,external)
                VALUES ('worker',:worker,clock_timestamp(),true,true)
                ON CONFLICT (service) DO UPDATE SET lease=EXCLUDED.lease, seen=EXCLUDED.seen
            """), {"worker": old})
        await supervision.worker_pulse(state, current, 0, 0, None)
        returned = await report()
        assert returned["workers"] == 2 and returned["unverified_workers"] == 1
        assert str(old) not in str(returned) and str(current) not in str(returned)
    finally:
        await runtime.stop()
