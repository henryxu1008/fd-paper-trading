"""Negative controls for the offline drill, independent of the Docker smoke test."""
import base64
import gzip
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import orjson
import pytest

from fd_paper_trading.config import Settings


def test_public_reconnects_have_separate_venue_cadences():
    from fd_paper_trading.paper_exchange.workspace import WorkspaceLimits

    first, second = WorkspaceLimits(), WorkspaceLimits()
    delays = [next(first.public_intervals) for _ in range(500)]
    assert all(.1 <= delay <= 1 for delay in delays)
    assert max(delays.count(d) for d in set(delays)) <= 27
    assert next(second.public_intervals) == delays[0] == 1


@pytest.mark.parametrize("pool,normal,cluster", [(0, 18, 18), (5, 5, 5), (20, 18, 18), (28, 18, 22),
                                                  (30, 18, 24), (50, 18, 24)])
async def test_reader_capacity_preserves_the_queue_and_reverts_on_failure(pool, normal, cluster):
    from fd_paper_trading.paper_exchange.workspace import WorkspaceLimits

    limits = WorkspaceLimits(pool_size=pool)
    limiter = limits.placements
    assert limiter.total_tokens == normal
    async with limits.trading(operation="order"):
        with pytest.raises(RuntimeError, match="shutdown"), limits.with_readers():
            assert limits.placements is limiter and limiter.borrowed_tokens == 1
            assert limiter.total_tokens == cluster
            raise RuntimeError("shutdown")
        assert limiter.total_tokens == normal and limiter.borrowed_tokens == 1
    assert not limiter.borrowed_tokens
    limiter.total_tokens = 1
    with limits.with_readers():
        assert limiter.total_tokens == 1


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
    def stage(n):
        return dict(count=n, p50_ms=0, p95_ms=20, p99_ms=40)

    return dict(
        active=4, duration_seconds=6,
        http=dict(requests=36, deferred_batches=1, parallel_batches=0, retry_batches=4, confirmed_retries=8, peak_clients=4, peak_server_order_requests=4, errors=0,
                  phases={name: stage(8) for name in capacity.ORDER_PHASES},
                  followup={k: stage(4 if k.startswith("cancel.") else 8) for k in capacity.FOLLOWUP_PHASES},
                  round_peaks=[4, 4], server_place=dict(count=8, p50_ms=80, p95_ms=400, p99_ms=900),
                  latency={k: dict(count=4 if k == "cancel" else 8, p50_ms=100, p95_ms=500, p99_ms=1000)
                           for k in ("place", "lookup", "replay", "cancel", "portfolio")}),
        market=dict(subscriptions=8, min_frames=6, min_updates=3, max_stall_ms=2000),
        ledger=dict(wallets=8, command_effects=12, duplicates=0, differences=0),
        sql=dict(statements=182, per_request={k: dict(count=n, total=n * 4, maximum=5)
                                             for k, n in (("place", 8), ("portfolio", 8), ("cancel", 4))}),
    )


@pytest.mark.parametrize(("path", "bad"), [
    ("active", 3), ("duration_seconds", 5.9), ("http.peak_clients", 3),
    ("http.round_peaks", [4]), ("http.round_peaks", [4, 0]), ("http.round_peaks", [3, 3]),
    ("http.server_place.count", 7), ("http.server_place.p95_ms", float("nan")),
    ("http.peak_server_order_requests", 2), ("http.errors", 1),
    ("http.parallel_batches", -1), ("http.parallel_batches", 4),
    ("http.deferred_batches", 5), ("http.deferred_batches", -1), ("http.retry_batches", 0), ("http.confirmed_retries", 9),
    ("http.followup.cancel/auth.count", 8), ("http.followup.portfolio/execute.count", 6),
    ("http.phases.order/admission.p95_ms", float("nan")), ("http.phases.order/risk.p50_ms", -1),
    ("http.phases.order/admission", None), ("http.followup.cancel/admission.count", 4.0),
    ("http.followup.cancel/execute.p99_ms", 10), ("http.followup.portfolio/admission.p50_ms", None),
    ("sql.per_request.place.count", 7), ("sql.per_request.cancel.total", 500),
    ("http.latency.cancel.p50_ms", True), ("http.latency.place.p95_ms", "slow"),
    ("http.latency.portfolio.p95_ms", float("nan")), ("http.latency.cancel.p50_ms", 600),
    ("http.latency.lookup.p50_ms", 501), ("http.latency.replay.p99_ms", float("inf")),
    ("http.latency.cancel.count", 3), ("http.latency.replay.count", 7), ("http.latency.place.count", 8.0),
    ("market.subscriptions", 7), ("market.min_frames", 1), ("market.min_updates", 0), ("market.max_stall_ms", 15000),
    ("http.requests", 35), ("http.requests", 36.0), ("http.errors", False), ("ledger.duplicates", False),
    ("ledger.wallets", 7), ("ledger.command_effects", 13), ("ledger.duplicates", 1),
    ("ledger.differences", 1), ("sql.statements", 225), ("sql.statements", 0),
])
def test_partial_or_invalid_measurements_are_not_baselines(capacity, measurements, path, bad):
    profile = capacity.PROFILES["smoke"]
    capacity.validate(profile, measurements)
    *keys, field = path.split(".")
    target = measurements
    for key in keys:
        target = target[key.replace("/", ".")]
    target[field] = bad
    with pytest.raises(RuntimeError):
        capacity.validate(profile, measurements)


@pytest.mark.parametrize("role", ["primary", "replica", "old-replica"])
async def test_http_pool_retires_idle_connections_before_server_close(capacity, role, monkeypatch):
    import asyncio
    from time import monotonic

    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from fd_paper_trading.api.replica import HTTP_IDLE_SECONDS

    # Hold two different sockets open and let both look connected until
    # the next request crosses the server's idle deadline. No wall sleeps.
    server_idle = capacity.PRIMARY_IDLE_SECONDS if role == "primary" else HTTP_IDLE_SECONDS
    if role == "old-replica":
        # Reproduce the old 45-second client / 5-second server mismatch.
        server_idle = 5
    else:
        assert server_idle > capacity.PROFILES["scale"].period_seconds
    shift = 0
    monkeypatch.setattr(aiohttp.connector, "monotonic", lambda: monotonic() + shift)
    warm = set()
    paired = asyncio.Event()
    stale = []

    async def receipt(request):
        if not shift:
            warm.add(request.transport)
            if len(warm) == 2:
                paired.set()
            await paired.wait()
        elif request.transport in warm:
            stale.append(request.transport)
            request.transport.close()
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/", receipt)
    pool = (aiohttp.TCPConnector(limit=0, keepalive_timeout=45) if role == "old-replica"
            else capacity.http_pool(server_idle))
    async with asyncio.timeout(10), TestServer(app) as server, aiohttp.ClientSession(connector=pool) as client:
        async def read():
            async with client.get(server.make_url("/")) as response:
                assert await response.text() == "ok"

        await asyncio.gather(read(), read())
        shift = server_idle
        if role == "old-replica":
            with pytest.raises((aiohttp.ServerDisconnectedError, aiohttp.ClientOSError)):
                await read()
            assert set(stale) == warm
        else:
            await read()
            assert len(warm) == 2 and not stale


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
    with pytest.raises(RuntimeError, match="public candles"):
        capacity.public_tick(gzip.compress(valid.encode()))
    packed = gzip.compress(orjson.dumps({"market": {"time": 10, "detail": {"candles": [{}] * 240}}}))
    assert capacity.public_tick(packed) == 10
    with pytest.raises((gzip.BadGzipFile, EOFError)):
        capacity.public_tick(packed[:-4])
    with pytest.raises(RuntimeError, match="unexpected public frame"):
        capacity.public_tick(gzip.compress(b'{"market":{"time":10},"account":{}}'))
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


def test_failed_measurement_keeps_diagnostics_but_cannot_pass(capacity, measurements, tmp_path):
    report = tmp_path / "probe.json"
    measurements["http"]["errors"] = 1
    with pytest.raises(RuntimeError, match="HTTP"):
        capacity.publish("smoke", "5" * 40, measurements, report)
    rejected = orjson.loads(report.read_bytes())
    assert rejected["status"] == "failed" and rejected["http"] == measurements["http"]


def hundred_concurrent(p, measurements):
    count, seconds = 100 * p.rounds, p.rounds * p.period_seconds
    measurements.update(active=100, duration_seconds=seconds, late_rounds=0)
    measurements["market"].update(subscriptions=500, min_frames=seconds, min_updates=seconds // 2)
    measurements["ledger"].update(wallets=1000, command_effects=count * 3 // 2)
    http = measurements["http"]
    http.update(requests=count * 9 // 2, retry_batches=count // 10, confirmed_retries=count, peak_clients=100,
                peak_server_order_requests=100)
    http["round_peaks"] = [100] * p.rounds
    http["server_place"]["count"] = count
    for stage in http["phases"].values():
        stage["count"] = count
    http["latency"]["place"].update(p50_ms=300, p95_ms=740, p99_ms=1112)
    for key, bucket in http["latency"].items():
        bucket["count"] = count // 2 if key == "cancel" else count
    for key, stage in http["followup"].items():
        stage["count"] = count // 2 if key.startswith("cancel.") else count
    for key, op in measurements["sql"]["per_request"].items():
        n = http["latency"][key]["count"]
        op.update(count=n, total=4 * n)
    measurements["sql"]["statements"] = count * 20
    return measurements


@pytest.fixture
def soak_measurements(capacity, measurements):
    return hundred_concurrent(capacity.PROFILES["soak"], measurements)


@pytest.fixture
def comparison(capacity, measurements, monkeypatch, tmp_path):
    import exchange_compare

    batch, revisions = "local-" + uuid4().hex, dict(A="a" * 40, B="b" * 40)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("FD_EXCHANGE_BATCH", batch)
    sample = hundred_concurrent(capacity.PROFILES["burst"], measurements)
    sample["http"]["flows"] = {name: dict(count=100, p50_ms=410, p95_ms=530, p99_ms=580)
                               for name in ("immediate", "rest_cancel")}
    sample["sql"].update(peak_connections=26, new_connections=0)
    sample.update(process_cpu_seconds=2.3,
                  process=dict(gc_ms=20, half_bursts=[dict(cpu_ms=50, wall_ms=80)] * 2, process_peak_rss_kib=123456),
                  environment=dict(pool_size=30, max_overflow=0, placement_slots=18, system="Linux",
                                   python="3.12", cpu=dict(logical=4), postgres=capacity.IMAGE, event_loop="uvloop"))
    path = tmp_path / "raw.json"
    reports = []
    for label in "ABBAAB":
        sample["http"]["latency"]["place"].update(p50_ms=230 if label == "A" else 200, p95_ms=500, p99_ms=1000)
        capacity.publish("burst", revisions[label], sample, path)
        reports.append(orjson.loads(path.read_bytes()))
    return exchange_compare, reports, revisions, batch


def test_adjacent_comparison_preserves_individual_goals_even_when_the_median_passes(capacity, comparison):
    driver, reports, revisions, batch = comparison
    result = driver.compare(reports, revisions, batch)
    assert result["status"] == "passed"
    assert result["read_p95_increases_ms"] == {}
    assert result["medians"]["rest_cancel.p95_ms"]["B"] == 530
    assert result["medians"]["immediate.p50_ms"]["B"] == 410
    assert result["medians"]["peak_connections"]["B"] == 26
    assert result["medians"]["new_connections"]["B"] == 0
    assert result["medians"]["process_peak_rss_kib"]["B"] == 123456
    assert result["medians"]["place.p50_ms"] == dict(A=230, B=200, delta=-30)
    report = reports[-1]
    report["http"]["latency"]["place"]["p50_ms"] = 201
    report["first_order_goal"] = capacity.latency_review(report["http"])
    report.update(acceptance=capacity.acceptance("burst", report), status="held")
    result = driver.compare(reports, revisions, batch)
    assert result["status"] == "held" and result["medians"]["place.p50_ms"]["B"] == 200
    message = driver.summary(result)
    assert "6B" in message and "201 / 500 / 1000" in message and "p50_ms" in message
    assert all(f"{key}.p95_ms" in message for key in report["http"]["latency"])


def test_read_latency_warning_is_independent_of_first_placement_goal(comparison, capsys, monkeypatch):
    driver, reports, revisions, batch = comparison
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", "summary.md")
    for row in (reports[1], reports[2]):
        row["http"]["latency"]["lookup"]["p95_ms"] = 520.51
        row["http"]["latency"]["replay"]["p95_ms"] = 500.01
    result = driver.compare(reports, revisions, batch)
    assert result["status"] == "passed"
    assert result["read_p95_increases_ms"] == {"lookup": 20.51, "replay": .01}
    warning = "Higher median P95 (B - A): lookup +20.51 ms, replay +0.01 ms"
    assert warning in driver.summary(result)
    driver.log_results(result)
    log = capsys.readouterr().out
    assert "::warning::" + warning in log
    assert "Median B place=200/500/1000 replay=100/500.01 lookup=100/520.51" in log
    assert "peak_connections=26 new_connections=0" in log and "process_peak_rss_kib=123456" in log
    assert "requests=900 errors=0" in log


def test_non_linux_burst_does_not_substitute_zero_for_unknown_peak_memory(comparison):
    driver, reports, revisions, batch = comparison
    for row in reports:
        row["environment"].update(system="Windows", max_overflow=2)
        row["process"]["process_peak_rss_kib"] = None
        row["sql"]["peak_connections"] = 32
    result = driver.compare(reports, revisions, batch)
    assert result["medians"]["peak_connections"]["A"] == 32
    assert "process_peak_rss_kib" not in result["medians"]


@pytest.mark.parametrize(("field", "bad"), [
    ("batch", "local-" + "0" * 32), ("revision", "a" * 40), ("status", "held"),
    ("source", "other"), ("environment.pool_size", 19), ("target.active", 99), ("late_rounds", 1),
    ("http.round_peaks", [100, 99]), ("http.errors", 1), ("ledger.duplicates", 1), ("ledger.differences", 1),
    ("sql.statements", 20000), ("http.latency.lookup.count", 199), ("http.latency.place.p50_ms", 210),
    ("process.half_bursts", []), ("process_cpu_seconds", float("nan")),
    ("http.flows.rest_cancel.count", 99), ("http.flows.immediate.p95_ms", 600),
    ("sql.peak_connections", 31), ("sql.peak_connections", 0), ("sql.new_connections", -1),
    ("process.process_peak_rss_kib", None), ("process.process_peak_rss_kib", 0),
])
def test_comparison_rejects_invalid_or_mixed_evidence(comparison, field, bad):
    driver, reports, revisions, batch = comparison
    row = reports[1]
    *parts, key = field.split(".")
    for part in parts:
        row = row[part]
    row[key] = bad
    with pytest.raises(RuntimeError):
        driver.compare(reports, revisions, batch)


def test_comparison_cli_binds_each_run_and_invalidates_stale_results(comparison, tmp_path, monkeypatch):
    import sys

    driver, reports, revisions, batch = comparison
    output = tmp_path / "comparison.json"
    summary = tmp_path / "summary.md"
    monkeypatch.setattr(sys, "argv", ["exchange_compare.py", "--report", str(output)])
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(driver, "_previous_revision", lambda: revisions["A"])
    monkeypatch.setattr(driver, "checkout_revision", lambda: revisions["B"])
    monkeypatch.setattr(driver, "unpack_previous", lambda directory, rev: None)
    monkeypatch.setattr(driver, "unpack_candidate", lambda directory, rev: None)
    monkeypatch.setattr(driver, "batch_id", lambda: batch)
    seen = []

    def measure(directory, path):
        assert orjson.loads(path.read_bytes()) == {"status": "incomplete"}
        seen.append(directory.name)
        raw = reports[len(seen) - 1]
        path.write_bytes(orjson.dumps(raw))
        return raw

    monkeypatch.setattr(driver, "measure", measure)
    driver.main()
    assert "".join(seen) == "ABBAAB"
    assert orjson.loads(output.read_bytes())["status"] == "passed"
    assert "lookup.p95_ms" in summary.read_text(encoding="utf-8")
    seen.clear()
    reports[0]["ledger"]["duplicates"] = 1
    with pytest.raises(RuntimeError, match="ledger"):
        driver.main()
    assert orjson.loads(output.read_bytes())["status"] == "failed"
    assert "Invalid measurement" in summary.read_text(encoding="utf-8")


def test_soak_needs_full_server_overlap_and_sustained_cadence(capacity, soak_measurements):
    p = capacity.PROFILES["soak"]
    measurements = soak_measurements
    http = measurements["http"]
    capacity.validate(p, measurements)
    assert not capacity.latency_review(http)["achieved"]
    for key, bad in (("p95_ms", 1500), ("p99_ms", 2200)):
        value = http["latency"]["place"][key]
        http["latency"]["place"][key] = bad
        with pytest.raises(RuntimeError, match="latency"):
            capacity.validate(p, measurements)
        http["latency"]["place"][key] = value
    for actual in (2, 99):
        http.update(peak_server_order_requests=actual)
        with pytest.raises(RuntimeError, match="concurrency"):
            capacity.validate(p, measurements)
    http.update(peak_server_order_requests=100)
    with pytest.raises(RuntimeError, match="cadence"):
        capacity.validate(p, dict(measurements, late_rounds=1))
    with pytest.raises(RuntimeError, match="cadence"):
        capacity.validate(p, dict(measurements, duration_seconds=3600))


@pytest.mark.parametrize("system", ["Windows", "Linux"])
def test_soak_publishes_measured_queues_only_against_matching_linux_run(capacity, soak_measurements, system, tmp_path):
    report = tmp_path / "soak.json"
    http = soak_measurements["http"]
    http["latency"]["place"].update(p50_ms=210, p95_ms=400, p99_ms=425)
    http["phases"]["order.admission"].update(p50_ms=123, p95_ms=300, p99_ms=350)
    http["followup"]["cancel.admission"].update(p50_ms=110, p95_ms=265, p99_ms=310)
    http["followup"]["portfolio.admission"].update(p50_ms=120, p95_ms=230, p99_ms=300)
    capacity.publish("soak", "5" * 40, dict(soak_measurements, environment={"system": system}), report)
    payload = orjson.loads(report.read_bytes())
    assert payload["status"] == "held"
    assert payload["acceptance"]["correctness"] is True
    assert payload["acceptance"]["failures"] == ["first_order_goal"]
    assert payload["first_order_goal"]["met"] == dict(p50_ms=False, p95_ms=True, p99_ms=True)
    assert not payload["first_order_goal"]["achieved"]
    assert "endurance_recovery" not in payload and "scale_recovery" not in payload
    if system == "Windows":
        assert "latency_vs_83" not in payload and "admission_vs_83" not in payload
        return
    assert set(payload["latency_vs_83"]) == set(http["latency"])
    place = payload["latency_vs_83"]["place"]["p50_ms"]
    assert (place["before"], place["after"]) == (237.57, 210) and place["change_pct"] < 0
    queues = payload["admission_vs_83"]
    assert queues["order.admission"]["p50_ms"]["after"] == 123
    assert queues["cancel.admission"]["p95_ms"]["change_pct"] > 0
    assert queues["portfolio.admission"]["p95_ms"]["change_pct"] < 0
    assert queues["portfolio.admission"]["p99_ms"]["before"] == 300.11


def test_subscribe_validates_owner_delta_and_inflight_sql(capacity):
    owner = SimpleNamespace(uid=uuid4())
    sub = capacity.Subscription(owner)
    profile = {"user": {"id": str(owner.uid)}, "sequence": 1}

    market = {"market": {"time": 2, "detail": {"candles": [{}] * 240}}}
    field = base64.b64encode(gzip.compress(orjson.dumps(market))).decode("ascii")

    def frame(key, account):
        return orjson.dumps({"market_gzip": field, key: account})

    with pytest.raises(RuntimeError, match="private frame"):
        sub.tick(orjson.dumps(dict(market, account=profile)))
    with pytest.raises(RuntimeError, match="public frame"):
        bad = base64.b64encode(gzip.compress(orjson.dumps(dict(market, account=profile)))).decode("ascii")
        sub.tick(orjson.dumps({"market_gzip": bad, "account": profile}))

    with pytest.raises(RuntimeError, match="delta"):
        sub.tick(frame("account_delta", profile))
    with pytest.raises(RuntimeError, match="owner"):
        sub.tick(frame("account", dict(profile, user={"id": str(uuid4())})))
    assert sub.tick(frame("account", dict(profile, history={"entries": [{"sequence": 1}]}))) == 2
    assert sub.tick(frame("account_delta", profile)) == 2
    with pytest.raises(RuntimeError, match="delta"):
        sub.tick(frame("account_delta", dict(profile, sequence=2)))
    # A query which started during warmup can finish after monitoring began.
    monitor = capacity.Monitor(None)
    monitor.after(None, None, "", None, SimpleNamespace(), False)
    assert not monitor.queries


def test_mixed_requires_scheduler_private_deltas_and_verified_wallets(capacity, measurements):
    profile = capacity.Profile(8, 4, 8, 2, 3, private=4, extra_tabs=1)
    jobs = ["settlement", "accounting", "queue_retention", "webhooks", "supervision"]
    health = {n: dict(runs=3, failures=0, max_duration_ms=5, max_start_gap_ms=2001, overruns=0) for n in jobs}
    mixed = dict(skipped_runs=dict.fromkeys(jobs, 0), cycle_health=health, private_streams=5, owners=4, deltas=12, private_frames=30, scheduler=True,
                 retention_runs=3, job_failures=0, accounting_runs=3, reconciled=8, drain_ms=500, failures=0, seeded_unread=10000)
    measurements.update(mixed=mixed, late_rounds=0)
    measurements["sql"].update(inbox_queries=6, wallet_lock_queries={"count": 12})
    capacity.validate(profile, measurements)
    with pytest.raises(RuntimeError, match="cadence"):
        capacity.validate(profile, dict(measurements, late_rounds=1))
    for key, value in (("private_streams", 4), ("owners", 3), ("deltas", 0), ("failures", 1),
                       ("retention_runs", 0), ("job_failures", 1),
                       ("reconciled", 7), ("drain_ms", 60001), ("scheduler", False), ("seeded_unread", 10), ("accounting_runs", 1)):
        with pytest.raises(RuntimeError):
            capacity.validate(profile, dict(measurements, mixed={**mixed, key: value}))
    for bad in (dict(skipped_runs={}), dict(skipped_runs={**mixed["skipped_runs"], "settlement": -1}),
                dict(cycle_health={**health, "settlement": dict(health["settlement"], failures=1)}),
                dict(cycle_health={**health, "settlement": dict(health["settlement"], max_duration_ms=float("inf"))}),
                dict(cycle_health={**health, "webhooks": dict(health["webhooks"], overruns=4)})):
        with pytest.raises(RuntimeError, match="scheduler"):
            capacity.validate(profile, dict(measurements, mixed={**mixed, **bad}))
    measurements["sql"]["inbox_queries"] = 30
    with pytest.raises(RuntimeError):
        capacity.validate(profile, measurements)


@pytest.mark.parametrize(("key", "bad"), [
    ("readers", 1), ("restart_ms", 0), ("notifications_min", 0), ("reconnects", 1),
    ("consumers", 0), ("checked", 47), ("active_lanes", 0), ("online", 19),
    ("passive_reads", 19), ("receipt_reads", 15), ("equity_points", 9), ("observed_hours", 0),
])
def test_distributed_workload_requires_distinct_users_and_visible_work(capacity, key, bad):
    p = capacity.PROFILES["cluster"]
    cluster = dict(readers=2, restart_ms=3000, notifications_min=2, reconnects=0, consumers=1,
                   checked=64, active_lanes=4, observed_hours=1, equity_points=10, online=20, passive_reads=20, receipt_reads=16)
    capacity.validate_cluster(p, dict(cluster=cluster))
    cluster[key] = bad
    with pytest.raises(RuntimeError):
        capacity.validate_cluster(p, dict(cluster=cluster))


def test_idle_process_cannot_be_counted_as_a_consumer(capacity):
    p = capacity.PROFILES["scale"]
    c = dict(readers=3, restart_ms=3000, notifications_min=2, reconnects=0, consumers=3,
             checked=10000, active_lanes=8, observed_hours=1, equity_points=500,
             online=1000, passive_reads=1500, receipt_reads=600)
    with pytest.raises(RuntimeError, match="PgQueuer"):
        capacity.validate_cluster(p, dict(cluster=c))
    c["active_lanes"] = 12
    capacity.validate_cluster(p, dict(cluster=c))


def test_worker_lifetime_notifies_all_lanes_and_only_that_workers_lanes(capacity):
    import multiprocessing
    from capacity_cluster import LANES, _ParentClosed

    ctx = multiprocessing.get_context("spawn")
    first, owner = ctx.Pipe(duplex=False)
    second, other = ctx.Pipe(duplex=False)
    with first, owner, second, other:
        signal = _ParentClosed(first)
        assert not signal.is_set()
        owner.close()
        assert all(signal.is_set() for _ in range(LANES))
        assert not _ParentClosed(second).is_set()


def test_online_count_excludes_duplicate_and_unauthenticated_users(capacity):
    first = SimpleNamespace(uid=uuid4(), headers={"Authorization": "fixture"})
    second = SimpleNamespace(uid=uuid4(), headers={})
    assert capacity.authenticated_users([first, first, second]) == 1


def test_contention_is_compared_only_with_the_matching_scenario(capacity, measurements):
    http = measurements["http"]
    http["phases"]["order.admission"]["p95_ms"] = 1800
    http["latency"]["replay"]["p95_ms"] = 500
    measurements["mixed"] = {"skipped_runs": {"settlement": 10, "accounting": 15}}
    assert capacity.contention("scale", measurements)["improved"] == {
        "admission_p95_ms": True, "replay_p95_ms": True, "skipped": False}
    assert capacity.contention("endurance", measurements)["improved"] == {
        "admission_p95_ms": False, "replay_p95_ms": True, "skipped": True}
    for invalid in (0, float("inf"), float("nan")):
        http["latency"]["replay"]["p95_ms"] = invalid
        with pytest.raises(RuntimeError, match="contention"):
            capacity.contention("soak", measurements)


@pytest.mark.parametrize("operation", ["place", "cancel", "portfolio"])
def test_large_bursts_budget_each_operation_even_when_the_total_is_small(capacity, measurements, operation):
    http, sql = measurements["http"], measurements["sql"]
    expected = dict(place=200, cancel=100, portfolio=200)
    for key, data in http["followup"].items():
        data["count"] = expected[key.split(".")[0]]
    sql["statements"] = 5000
    for key, stats in sql["per_request"].items():
        limit = capacity.MEAN_SQL_LIMITS[key]
        stats.update(count=expected[key], total=expected[key] * limit, maximum=limit + 2)
    capacity.validate_operations(http, sql, expected)
    sql["per_request"][operation]["total"] += 1
    with pytest.raises(RuntimeError, match=f"{operation} SQL budget"):
        capacity.validate_operations(http, sql, expected)


def test_latency_comparison_keeps_each_workload_and_tail_independent(capacity, measurements):
    http = measurements["http"]
    http["latency"]["cancel"].update(p95_ms=2000, p99_ms=2200)
    public = capacity.latency_comparison("soak", http)
    mixed = capacity.latency_comparison("endurance", http)
    assert public["place"]["p95_ms"]["before"] == 855.38
    assert public["cancel"]["p95_ms"]["change_pct"] > 0 > mixed["cancel"]["p95_ms"]["change_pct"]
    assert mixed["portfolio"]["p99_ms"]["before"] == 4124.19
    scale = capacity.latency_comparison("scale", http, capacity.REFERENCE_83)
    assert scale["place"]["p50_ms"]["before"] == 502.04
    del http["latency"]["cancel"]["p99_ms"]
    with pytest.raises(RuntimeError, match="cancel"):
        capacity.latency_comparison("scale", http, capacity.REFERENCE_83)


def test_scale_must_recover_each_tail_even_when_faster_than_v81(capacity, measurements):
    http = measurements["http"]
    for name, goal in (("place", 1518), ("replay", 1477.35), ("lookup", 411.33)):
        http["latency"][name].update(p95_ms=goal, p99_ms=goal + 100)
    assert capacity.scale_review(http)["achieved"]
    for op in ("place", "replay", "lookup"):
        latency = http["latency"][op]
        latency["p95_ms"] += 1
        delta = capacity.latency_comparison("scale", http, capacity.REFERENCE_81)
        assert set(delta) == set(http["latency"])
        assert delta[op]["p95_ms"]["change_pct"] < 0
        review = capacity.scale_review(http)
        assert not review["achieved"] and not review["met"][op]
        latency["p95_ms"] -= 1
    http["latency"]["lookup"]["p95_ms"] = float("nan")
    with pytest.raises(RuntimeError, match="invalid burst"):
        capacity.scale_review(http)


@pytest.mark.parametrize("slow", ["cancel", "portfolio"])
def test_endurance_must_recover_both_tails_even_when_faster_than_v83(capacity, measurements, slow):
    http = measurements["http"]
    targets = {"cancel": 1557.17, "portfolio": 1583.36}
    for op, value in targets.items():
        http["latency"][op].update(p95_ms=value, p99_ms=2100)
    assert capacity.endurance_review(http)["achieved"]
    http["latency"][slow]["p95_ms"] += 0.01
    delta = capacity.latency_comparison("endurance", http, capacity.REFERENCE_83)
    assert delta[slow]["p95_ms"]["change_pct"] < 0
    assert delta["place"]["p50_ms"]["before"] == 697.96
    review = capacity.endurance_review(http)
    assert not review["achieved"] and review["target_p95_ms"] == targets
    assert review["met"] == {op: op != slow for op in targets}
    http["latency"][slow]["p95_ms"] = float("nan")
    with pytest.raises(RuntimeError, match="invalid endurance"):
        capacity.endurance_review(http)


def test_monitor_removes_collection_hook_on_error(capacity):
    import gc
    from sqlalchemy import create_engine

    engine = create_engine("sqlite://")
    probe = capacity.Monitor(None)
    with pytest.raises(ValueError), probe.observe(engine):
        assert probe.collection in gc.callbacks
        probe.collection("start", {})
        probe.collection("stop", {})
        raise ValueError
    assert probe.collection not in gc.callbacks
    assert probe.process()["collections"] >= 1


@pytest.mark.parametrize("configured", [False, True])
def test_server_collection_policy_is_scoped_and_respects_overrides(monkeypatch, configured):
    from fd_paper_trading import venue_loop

    previous = (123, 4, 5) if configured else (700, 10, 10)
    thresholds = [previous]
    monkeypatch.setattr(venue_loop, "sys", SimpleNamespace(implementation=SimpleNamespace(name="cpython"),
                                                        version_info=(3, 12)))
    monkeypatch.setattr(venue_loop, "gc", SimpleNamespace(
        get_threshold=lambda: thresholds[-1], set_threshold=lambda *v: thresholds.append(v),
        isenabled=lambda: True, collect=lambda: None,
    ))

    def abort(_):
        assert thresholds[-1] == (previous if configured else (16384, 10, 10))
        raise RuntimeError("early server exit")

    monkeypatch.setattr(venue_loop, "run", abort)
    with pytest.raises(RuntimeError, match="early server exit"):
        venue_loop.run_server(None)
    assert thresholds[-1] == previous
    assert len(thresholds) == (1 if configured else 3)


@pytest.mark.parametrize("platform,current,called", [
    ("win32", 0, False), ("linux", 0, True), ("linux", 8, False), ("linux", -1, False),
])
def test_worker_priority_is_only_a_background_hint(monkeypatch, platform, current, called):
    from fd_paper_trading import venue_loop

    changes = []

    def hint(*args):
        changes.append(args)
        raise PermissionError

    monkeypatch.setattr(venue_loop, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(venue_loop, "os", SimpleNamespace(
        getpriority=lambda *args: current, setpriority=hint, PRIO_PROCESS=1,
    ))
    monkeypatch.setattr(venue_loop, "run_server", lambda task: task)
    assert venue_loop.run_accounting_worker("running") == "running"
    assert changes == ([(1, 0, 5)] if called else [])


def test_target_is_distinct_from_measured_capacity(capacity):
    assert capacity.PROFILES["scale"].enrolled == 10000
    p = capacity.PROFILES["endurance"]
    assert p.rounds * p.period_seconds == 3600
    assert (p.active, p.online, p.private, p.streams - p.private) == (200, 1000, 500, 2000)
    latency = dict(p50_ms=200, p95_ms=500, p99_ms=1000)
    http = dict(latency=dict(place=latency))
    assert capacity.latency_review(http)["achieved"]
    for key in latency:
        latency[key] += 0.01
        review = capacity.latency_review(http)
        assert not review["achieved"] and review["observed"] == latency
        assert review["met"] == {p: p != key for p in latency}
        latency[key] -= 0.01
    latency["p95_ms"] = float("nan")
    with pytest.raises(RuntimeError, match="latency"):
        capacity.latency_review(http)


async def test_server_measurement_excludes_retries_and_preserves_each_burst(capacity, monkeypatch):
    import asyncio

    ready, resume = asyncio.Event(), asyncio.Event()

    async def request(scope, receive, send):
        if scope.get("block"):
            ready.set()
            await resume.wait()

    monitor = capacity.Monitor(request)
    clock = iter((.75, 1, 1.125, 1.25, 1.5, 2, 3, 4))
    cpu = iter((2, 2.125, 7, 7.25))
    monkeypatch.setattr(capacity, "process_time", lambda: next(cpu))
    monkeypatch.setattr(capacity, "perf_counter", lambda: next(clock))
    order = dict(type="http", path=capacity.API + "/orders", headers=[(b"x-probe-operation", b"place")])
    monitor.start_round(2)
    first = asyncio.create_task(monitor(dict(order, block=True), None, None))
    await ready.wait()
    await monitor(dict(order, headers=[(b"x-probe-operation", b"replay")]), None, None)
    await monitor(order, None, None)
    resume.set()
    await first
    assert monitor.round_peak == 2 and monitor.orders == 0
    monitor.start_round(1)
    await monitor(order, None, None)
    assert monitor.round_peak == 1 and monitor.peak_orders == 2
    assert monitor.placement_ms == [125, 500, 1000]
    assert monitor.half_bursts == [dict(wall_ms=500, cpu_ms=125), dict(wall_ms=2000, cpu_ms=250)]


def test_cpu_visibility_is_distinct_from_process_affinity(capacity, monkeypatch):
    monkeypatch.setattr(capacity.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(capacity.os, "sched_getaffinity", lambda pid: {2, 5}, raising=False)
    context = capacity.cpu_context()
    assert context["logical"] == 8 and context["affinity"] == 2
    monkeypatch.delattr(capacity.os, "sched_getaffinity")
    assert capacity.cpu_context()["affinity"] is None


async def test_phase_sample_is_request_local_and_resets_even_when_rejected(capacity):
    import asyncio

    from fd_paper_trading.paper_exchange.telemetry import Telemetry, observe_order_phases

    telemetry = Telemetry()
    samples = []
    try:
        async def record(name):
            with telemetry.phase(name):
                await asyncio.sleep(0)

        task = asyncio.create_task(record("order.commit"))
        with pytest.raises(ValueError):
            with observe_order_phases(lambda name, seconds: samples.append(name)):
                await record("order.prepare")
                await task
                with telemetry.phase("order.risk"):
                    raise ValueError("test")
        await record("order.match")
        assert samples == ["order.prepare", "order.risk"]
        assert telemetry.registry.get_sample_value("paper_order_phase_seconds_count", {"phase": "order.commit"}) == 1
    finally:
        telemetry.provider.shutdown()


def test_all_order_stages_must_cover_the_measured_burst(capacity, measurements):
    measurements["http"]["phases"]["order.commit"]["count"] -= 1
    with pytest.raises(RuntimeError, match="phase"):
        capacity.validate(capacity.PROFILES["smoke"], measurements)


def test_one_peak_cannot_promote_full_soak(capacity, soak_measurements, tmp_path):
    http = soak_measurements["http"]
    http["latency"]["place"].update(p50_ms=162, p95_ms=270, p99_ms=321)
    http["round_peaks"][1:] = [1] * 59
    path = tmp_path / "report.json"
    gate = capacity.publish("soak", "5" * 40, dict(soak_measurements, environment={"system": "Linux"}), path)
    payload = orjson.loads(path.read_bytes())
    assert payload["status"] == "held" and payload["first_order_goal"]["achieved"]
    assert gate["failures"] == ["concurrency_coverage"]
    assert gate["required_rounds"] == 57 and gate["achieved_rounds"] == 1


@pytest.mark.parametrize("field", ["completed", "started", "scheduled", "timeouts", "rejected", "dropped",
                                    "failed", "target_per_second", "drain_ms", "per_window"])
def test_fixed_rate_rejects_missing_load(capacity, field):
    profile = capacity.PROFILES["sustained"]
    assert profile.paced and profile.enrolled == 10000 and profile.rounds * profile.period_seconds == 3600
    assert profile.active / profile.period_seconds == 20
    sample = dict(scheduled=72000, completed=72000, started=72000, per_window=[600] * 120, target_per_second=20,
                  dropped=0, failed=0, timeouts=0, rejected=0, peak_outstanding=10, pending_at_end=1, drain_ms=100,
                  scheduled_to_complete={"count": 72000}, launch_delay={"p99_ms": 10, "count": 72000})
    capacity.validate_arrival(profile, sample)
    sample[field] = [1200, 0] * 60 if field == "per_window" else 99999
    with pytest.raises(RuntimeError):
        capacity.validate_arrival(profile, sample)


async def test_fixed_rate_never_silently_waits_for_a_slow_client(capacity):
    import asyncio
    from capacity_arrival import schedule, perf_counter

    class Slow:
        async def trade(self, owner, rest):
            await asyncio.sleep(.2)

    profile = capacity.Profile(2, 2, 2, 2, .05, paced=True)
    report = await schedule(Slow(), [1, 2], profile, perf_counter())
    assert report["started"] == report["completed"] == 2 and report["dropped"] == 2
    with pytest.raises(RuntimeError):
        capacity.validate_arrival(profile, report)


@pytest.fixture
def rate_stage(measurements, capacity, monkeypatch):
    from copy import deepcopy

    def trial(p, _revision):
        stage = deepcopy(measurements)
        count = p.active * p.rounds
        seconds = p.period_seconds * p.rounds
        stage.update(active=p.active, duration_seconds=seconds, process_cpu_seconds=2, late_rounds=0)
        stage["environment"] = dict(system="test", event_loop="asyncio", python="3.12", cpu=dict(logical=4),
                                    pool_size=30, max_overflow=0, placement_slots=24, postgres=capacity.IMAGE)
        stage["resources"] = dict(samples=seconds, max_delay_ms=3, max_connections=100, pg_clients=30,
                                  lock_waiters=0, queued_checks=2, unverified_wallets=5)
        stage["arrivals"] = dict(
            scheduled=count, started=count, completed=count, dropped=0, rejected=0, timeouts=0, failed=0,
            launch_delay=dict(count=count, p50_ms=1, p95_ms=5, p99_ms=20),
            scheduled_to_complete=dict(count=count, p50_ms=500, p95_ms=1500, p99_ms=3000),
            driver_cpu_seconds=1, per_window=[p.active] * p.rounds, peak_outstanding=4,
            target_per_second=p.active / p.period_seconds, pending_at_end=1, drain_ms=50)
        stage["market"].update(subscriptions=p.streams, min_frames=seconds, min_updates=seconds // 2,
                               private_pending_at_end=1, private_drain_ms=200)
        stage["ledger"].update(wallets=p.enrolled, command_effects=count * 3 // 2)
        stage["cluster"] = dict(readers=p.replicas, restart_ms=3000, notifications_min=2, reconnects=0,
                                consumers=p.consumers, checked=p.enrolled, active_lanes=4, observed_hours=1,
                                equity_points=p.private, online=p.online, receipt_reads=count,
                                passive_reads=(p.online - p.private) * p.rounds)
        jobs = ["settlement", "accounting", "queue_retention", "webhooks", "supervision"]
        health = {n: dict(runs=3, failures=0, max_duration_ms=5, max_start_gap_ms=2001, overruns=0) for n in jobs}
        stage["mixed"] = dict(skipped_runs=dict.fromkeys(jobs, 0), cycle_health=health, private_streams=p.private,
                              owners=p.private, deltas=p.private, private_frames=400, scheduler=True, retention_runs=3,
                              job_failures=0, accounting_runs=3, verified_at_stop=p.enrolled, reconciled=p.enrolled,
                              drain_ms=500, failures=0, seeded_unread=10000)
        http = stage["http"]
        http.update(retry_batches=count, confirmed_retries=count, round_peaks=[], requests=count * 9 // 2)
        http["server_place"]["count"] = count
        for group in ("latency", "phases", "followup"):
            for name, value in http[group].items():
                value["count"] = count // 2 if name.startswith("cancel") else count
        sql = stage["sql"]
        sql.update(statements=count * 18, peak_connections=12, wallet_lock_queries={"count": count})
        for name, row in sql["per_request"].items():
            n = http["latency"][name]["count"]
            row.update(count=n, total=n * 4)
        return stage

    monkeypatch.setattr(capacity, "_trial", trial)
    monkeypatch.setattr(capacity, "batch_id", lambda: "ci-15-1")
    return trial


def test_independent_rates_revalidate_each_workflow_and_failed_stages(capacity, rate_stage, tmp_path, monkeypatch):
    output = tmp_path / "report.json"
    revision = "d" * 40
    gate = capacity.run_ladder(revision, output)
    payload = orjson.loads(output.read_bytes())
    assert gate == capacity.verify_ladder(payload, revision)
    assert gate["highest_verified_rps"] == 8
    assert gate["scheduled"] == gate["completed"] == 336
    assert gate["wallets_checked"] == 240 and gate["command_effects"] == 504
    assert [s["arrivals"]["target_per_second"] for s in payload["stages"]] == [2, 4, 8]
    for key, value in (("revision", "a" * 40), ("batch", "ci-15-2"), ("scope", "target"),
                       ("status", "held"), ("source", "public"), ("profile", "arrival"),
                       ("stages", payload["stages"][:-1]), ("stages", payload["stages"][::-1]),
                       ("acceptance", dict(gate, highest_verified_rps=20))):
        with pytest.raises(RuntimeError):
            capacity.verify_ladder({**payload, key: value}, revision)

    def interrupted(p, rev):
        if p == capacity.LADDER[1]:
            raise RuntimeError("driver unavailable")
        return rate_stage(p, rev)

    monkeypatch.setattr(capacity, "_trial", interrupted)
    with pytest.raises(RuntimeError, match="driver unavailable"):
        capacity.run_ladder(revision, output)
    partial = orjson.loads(output.read_bytes())
    assert partial["status"] == "failed" and len(partial["stages"]) == 1
    assert "acceptance" not in partial


@pytest.mark.parametrize("field", [
    "resources.samples", "resources.max_delay_ms", "resources.lock_waiters", "resources.pg_clients",
    "arrivals.completed", "arrivals.dropped", "arrivals.scheduled_to_complete.p95_ms",
    "http.peak_server_order_requests", "http.server_place.count", "mixed.reconciled", "ledger.differences",
    "cluster.receipt_reads", "environment.pool_size", "process_cpu_seconds", "sql.peak_connections",
    "batch", "revision", "market.private_drain_ms", "market.private_pending_at_end",
])
def test_rejects_inconsistent_rate_evidence(field, capacity, rate_stage, tmp_path):
    output = tmp_path / "report.json"
    capacity.run_ladder("d" * 40, output)
    payload = orjson.loads(output.read_bytes())
    row = payload["stages"][1]
    *keys, name = field.split(".")
    for k in keys:
        row = row[k]
    row[name] = 2000 if name == "p95_ms" else -1
    with pytest.raises(RuntimeError):
        capacity.verify_ladder(payload, "d" * 40)


def test_ladder_never_skips_a_held_lower_rate(capacity, rate_stage, tmp_path, monkeypatch):
    def slow(p, rev):
        stage = rate_stage(p, rev)
        if p == capacity.LADDER[1]:
            stage["arrivals"]["scheduled_to_complete"]["p99_ms"] = 3001
        return stage

    monkeypatch.setattr(capacity, "_trial", slow)
    output = tmp_path / "report.json"
    gate = capacity.run_ladder("d" * 40, output)
    assert not gate["passed"] and gate["highest_verified_rps"] == 2
    assert gate["failures"] == ["4rps.p99_ms"]
    report = orjson.loads(output.read_bytes())
    assert report["status"] == "held"
    report["status"] = "passed"
    report["acceptance"]["passed"] = True
    with pytest.raises(RuntimeError):
        capacity.verify_ladder(report, "d" * 40)
