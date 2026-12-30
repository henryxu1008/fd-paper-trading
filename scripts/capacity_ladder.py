"""Isolated fixed-rate sizing trials. No credentials, session IDs or queries in reports."""
import asyncio
from dataclasses import asdict
from math import isfinite
from time import perf_counter

from sqlalchemy import text

from capacity_workload import require
from exchange_batch import same
from fd_paper_trading.paper_exchange.database_backup import IMAGE


# Full driver workflow from the scheduled instant, including follow-up reads.
# Allow a quarter / half of a six-second account rotation, independently of
# the simultaneous first-order latency goal.
WORKFLOW_BUDGET_MS = {"p95_ms": 1500, "p99_ms": 3000}

# A fresh disposable database per stage. Report only aggregate pressure,
# never query text or process identifiers from PostgreSQL.
PRESSURE = text("""
    SELECT current_setting('max_connections')::integer AS max_connections,
           count(*) AS pg_clients,
           count(*) FILTER (WHERE wait_event_type = 'Lock') AS lock_waiters,
           (SELECT count(*) FROM exchange_work.fd_pgqueuer) AS queued_checks,
           (SELECT count(*) FROM exchange_wallets w WHERE NOT EXISTS (
               SELECT FROM exchange_reconciliations r
               WHERE w.user_id = r.user_id AND w.sequence = r.verified_sequence
                     AND r.report->>'ok' = 'true')) AS unverified_wallets
    FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
""")


async def sample_pressure(session_factory, start, seconds):
    """Sample each second of offered traffic, not the later audit/teardown."""
    peaks = {}
    delays = []
    for i in range(seconds):
        due = start + i + .5
        while (left := due - perf_counter()) > 0:
            await asyncio.sleep(left)
        async with session_factory() as db:
            row = (await db.execute(PRESSURE)).mappings().one()
        delays.append((perf_counter() - due) * 1000)
        for key, n in row.items():
            peaks[key] = max(peaks.get(key, 0), n)
    return dict(samples=len(delays), max_delay_ms=round(max(delays), 2), **peaks)


def _resources(stage, profile):
    metrics = stage["resources"]
    require(all(type(metrics[k]) is int and metrics[k] >= 0 for k in (
        "samples", "max_connections", "pg_clients", "lock_waiters", "queued_checks", "unverified_wallets"
    )) and metrics["samples"] == profile.period_seconds * profile.rounds
        and 0 < metrics["pg_clients"] <= metrics["max_connections"]
        and metrics["lock_waiters"] <= metrics["pg_clients"]
        and metrics["unverified_wallets"] <= profile.enrolled,
        "invalid database pressure measurements")
    elapsed = [metrics["max_delay_ms"], stage["arrivals"]["driver_cpu_seconds"], stage["process_cpu_seconds"]]
    require(all(type(v) in (float, int) and isfinite(v) and v >= 0 for v in elapsed)
            and metrics["max_delay_ms"] < 500, "incomplete per-second sampling")
    require(0 <= stage["mixed"]["verified_at_stop"] <= profile.enrolled
            and 0 <= stage["market"]["private_pending_at_end"] <= profile.private
            and 0 <= stage["market"]["private_drain_ms"] < 5000
            and stage["http"]["peak_clients"] <= stage["arrivals"]["peak_outstanding"],
            "inconsistent end-of-window observations")
    validate_pool(stage)


def validate_pool(stage):
    """Verify the measured primary uses the configured connection budget."""
    env = stage["environment"]
    require(env["postgres"] == IMAGE and env["system"] and env["python"] and env["event_loop"]
            and all(type(n) is int and n > 0 for n in
                    (env["pool_size"], env["placement_slots"], stage["sql"]["peak_connections"]))
            and type(env["max_overflow"]) is int and env["max_overflow"] >= 0
            and stage["sql"]["peak_connections"] <= env["pool_size"] + env["max_overflow"],
            "invalid capacity configuration")


def review(profiles, stages, validate):
    """A higher successful stage cannot bridge a lower failed stage."""
    require(type(stages) is list and len(stages) == len(profiles), "incomplete rate ladder")
    failures = []
    highest = scheduled = completed = effects = wallets = 0
    for profile, stage in zip(profiles, stages, strict=True):
        require(same(stage["target"], asdict(profile)), "wrong rate ladder target")
        require(same(stage["environment"], stages[0]["environment"]), "capacity environment changed")
        validate(profile, stage)
        _resources(stage, profile)
        flow = stage["arrivals"]
        latency = flow["scheduled_to_complete"]
        rate = profile.active // profile.period_seconds
        failures.extend(f"{rate}rps.{name}" for name, limit in WORKFLOW_BUDGET_MS.items()
                        if latency[name] > limit)
        if not failures:
            highest = rate
        scheduled += flow["scheduled"]
        completed += flow["completed"]
        effects += stage["ledger"]["command_effects"]
        wallets += stage["ledger"]["wallets"]
    return dict(passed=not failures, failures=failures, highest_verified_rps=highest, scheduled=scheduled,
                completed=completed, command_effects=effects, wallets_checked=wallets,
                workflow_budget_ms=dict(WORKFLOW_BUDGET_MS))
