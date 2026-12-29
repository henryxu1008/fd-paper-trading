"""Durable service health for the elected producer, competing workers and a read-only observer."""
import os
import re
from time import monotonic

from sqlalchemy import Boolean, text

from .health_codes import LAG, REASONS as REASONS
from .work_store import LEADER

# The one-key PostgreSQL advisory lock is split into two unsigned 32-bit parts.
_LOCK = f"""locktype='advisory' AND granted AND mode='ExclusiveLock'
    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
    AND classid={LEADER >> 32} AND objid={LEADER & 0xffffffff} AND objsubid=1"""
TIMEOUT = 30
# A pulse alone can outlive a dead backend. Its PID must still own the
# advisory lock, and the lease must be the one given to this boot's children.
CURRENT_LEASE = f"""SELECT EXISTS (
    SELECT FROM exchange_work.pulse AS p
    WHERE service='api' AND lease=$1
        AND seen BETWEEN clock_timestamp() - interval '{TIMEOUT} seconds' AND clock_timestamp()
        AND EXISTS (SELECT FROM pg_locks WHERE {_LOCK} AND pid=p.scheduler_pid)
)"""
CHECK_LEASE = text(CURRENT_LEASE.replace("$1", ":lease")).columns(current_lease=Boolean)
PRUNE_BATCH = 2000
PRUNE_BATCHES = 8
PRUNE_SECONDS = 2


def _deployment():
    from .acceptance import valid_identity

    target, build = os.getenv("FD_EXCHANGE_TARGET"), os.getenv("FD_EXCHANGE_RELEASE")
    if not valid_identity(target, build):
        target = build = None
    return target, build


async def elect(connection, lease, external):
    target, build = _deployment()
    # This statement must run on the session actually holding the advisory lock.
    if not await connection.fetchval(f"""
        INSERT INTO exchange_work.pulse(service, lease, seen, healthy, external, deployment, build, scheduler_pid)
        SELECT 'api', $1, clock_timestamp(), TRUE, $2, $3, $4, pg_backend_pid()
        WHERE EXISTS (SELECT FROM pg_locks WHERE {_LOCK} AND pid=pg_backend_pid())
        ON CONFLICT (service) DO UPDATE SET lease=EXCLUDED.lease, seen=EXCLUDED.seen,
            healthy=TRUE, external=EXCLUDED.external, deployment=EXCLUDED.deployment, build=EXCLUDED.build,
            scheduler_pid=EXCLUDED.scheduler_pid RETURNING TRUE
    """, lease, external, target, build):
        raise RuntimeError("Scheduler lock required")


async def heartbeat(connection, lease, healthy):
    return await connection.fetchval(f"""
        UPDATE exchange_work.pulse SET seen=clock_timestamp(), healthy=$2
        WHERE service='api' AND lease=$1
        AND EXISTS (SELECT FROM pg_locks WHERE {_LOCK} AND pid=pg_backend_pid())
        RETURNING TRUE
    """, lease, healthy)


async def record_attempt(db, worker, failed, *, processed=1):
    # A separate row per worker avoids a shared write hotspot in repeatable
    # read. Both the retry and the final acknowledgement use this transaction.
    await db.execute(text("""
        INSERT INTO exchange_work.audit_totals AS t (worker, processed, failed)
        VALUES (:worker, :processed, :failed) ON CONFLICT (worker) DO UPDATE
        SET processed=t.processed+EXCLUDED.processed, failed=t.failed+EXCLUDED.failed, updated_at=clock_timestamp()
    """), {"worker": worker, "processed": processed, "failed": int(failed)})


async def worker_pulse(state, worker, processed, failed, sample):
    # A clean idle poll does not erase the last failure or replace the last
    # completed trace. Fixed-size fields only, irrespective of wallet count.
    target, build = _deployment()
    fields = {"trace": None, "span": None, "parent": None, "duration_ms": None}
    if sample:
        fields.update({k: sample[k] for k in fields})
    async with state.db.session_factory.begin() as db:
        await db.execute(text("""
            INSERT INTO exchange_work.pulse AS p
                (service, lease, seen, healthy, external, trace, span, parent, duration_ms,
                 completed_at, trace_ok, deployment, build)
            VALUES ('worker', :worker, clock_timestamp(), :ok, :external,
                    :trace, :span, :parent, :duration_ms, clock_timestamp(), :trace_ok, :target, :build)
            ON CONFLICT (service) DO UPDATE SET seen=EXCLUDED.seen, lease=EXCLUDED.lease,
                healthy=CASE WHEN :idle THEN p.healthy ELSE EXCLUDED.healthy END,
                external=EXCLUDED.external, trace=coalesce(EXCLUDED.trace,p.trace),
                span=coalesce(EXCLUDED.span,p.span), parent=coalesce(EXCLUDED.parent,p.parent),
                duration_ms=coalesce(EXCLUDED.duration_ms,p.duration_ms),
                completed_at=CASE WHEN EXCLUDED.trace IS NULL THEN p.completed_at ELSE EXCLUDED.completed_at END,
                trace_ok=coalesce(EXCLUDED.trace_ok,p.trace_ok)
        """), dict(fields, worker=worker, ok=not failed, idle=not processed,
                   external=state.accounting_worker, target=target, build=build,
                   trace_ok=None if not sample else not sample["failed"]))


async def prune(db):
    await db.execute(text("""
        DELETE FROM exchange_work.worker_instances WHERE instance IN (
            SELECT instance FROM exchange_work.worker_instances
            WHERE seen < now() - interval '1 day' ORDER BY seen LIMIT 2000 FOR UPDATE SKIP LOCKED
        )
    """))
    # Compact retired workers into the legacy base counters atomically.
    await db.execute(text("""
        WITH retired AS (
            DELETE FROM exchange_work.audit_totals WHERE worker IN (
                SELECT worker FROM exchange_work.audit_totals
                WHERE updated_at < now() - interval '1 day' ORDER BY updated_at LIMIT 2000
            ) AND EXISTS (SELECT FROM exchange_work.pulse WHERE service='worker')
            RETURNING processed, failed
        )
        UPDATE exchange_work.pulse SET processed=processed+t.n, failed=failed+t.f
        FROM (SELECT sum(processed) AS n, sum(failed) AS f FROM retired) t
        WHERE service='worker' AND t.n IS NOT NULL
    """))
    # PgQueuer log entries have no payloads or exception text. Keep a bounded
    # cleanup transaction even after an outage.
    deleted = await db.execute(text("""
        DELETE FROM exchange_work.fd_pgqueuer_log WHERE id IN (
            SELECT id FROM exchange_work.fd_pgqueuer_log WHERE created < now() - interval '7 days'
            ORDER BY created, id LIMIT :batch FOR UPDATE SKIP LOCKED
        )
    """), {"batch": PRUNE_BATCH})
    return deleted.rowcount


async def maintain(state):
    """Catch up after downtime without holding the heartbeat connection or a long transaction."""
    deadline = monotonic() + PRUNE_SECONDS
    removed = 0
    for _ in range(PRUNE_BATCHES):
        async with state.db.session_factory.begin() as db:
            count = await prune(db)
        removed += count
        if count < PRUNE_BATCH or monotonic() >= deadline:
            break
    async with state.db.session_factory() as db:
        age = await db.scalar(text("""
            SELECT greatest(0, extract(epoch FROM now() - min(created)))::bigint
            FROM exchange_work.fd_pgqueuer_log
        """))
    state.telemetry.log_age.set(age)
    state.telemetry.logs_pruned.inc(removed)
    return removed


async def prepare_schedule_scan(db):
    # Queue churn can inflate planner estimates until the next ANALYZE.
    # JIT compilation alone can exhaust a producer or observer's budget.
    # Never change the session default when returning this pooled connection.
    await db.execute(text("SET LOCAL jit = off"))


async def summary(db, *, include_leader=False):
    await prepare_schedule_scan(db)
    # Operators also inspect older stores during rollback. Keep queue signals
    # visible there, but never credit a worker with no per-instance evidence.
    if await db.scalar(text("SELECT to_regclass('exchange_work.worker_health') IS NOT NULL")):
        query = "SELECT * FROM exchange_work.service_health CROSS JOIN exchange_work.worker_health"
    else:
        query = "SELECT *, 0 AS live_workers, 0 AS unverified_workers FROM exchange_work.service_health"
    row = (await db.execute(text(query))).mappings().one()
    alerts = []
    if not row.elected or not row.api_ok or row.api_age is None or not 0 <= row.api_age <= TIMEOUT:
        alerts.append("scheduler")
    # Every instance must match the elected build. Job failures stay on the
    # queue-level pulse since another consumer may complete the retry.
    if (not row.live_workers or (row.build and row.unverified_workers)
            or not row.worker_ok or row.worker_age is None or not 0 <= row.worker_age <= TIMEOUT
            or (row.elected and row.external is not None and row.external != row.separate)):
        alerts.append("worker")
    if row.age > LAG or row.age < 0 or row.overdue > LAG:
        alerts.append("queue")
    if row.difference:
        alerts.append("reconciliation")
    if row.recovery:
        alerts.append("recovery")
    result = dict(external=bool(row.external if row.elected else row.separate), api_age=row.api_age, worker_age=row.worker_age,
                  depth=row.depth, oldest=row.age, due=row.due, unqueued=row.unqueued, overdue=row.overdue,
                  processed=(row.processed or 0) + row.attempts, failed=(row.failed or 0) + row.errors, alerts=alerts)
    if include_leader:
        result.update(leader=row.scheduler_pid, target=row.deployment, release=row.build,
                      workers=row.live_workers, unverified_workers=row.unverified_workers)
    return result


async def latest_trace(db):
    row = (await db.execute(text("""
        SELECT trace, span, parent, duration_ms, trace_ok, extract(epoch FROM completed_at)::bigint AS at
        FROM exchange_work.pulse WHERE service='worker' AND external AND trace IS NOT NULL
    """))).mappings().one_or_none()
    if not row or not (re.fullmatch(r"[0-9a-f]{32}", row.trace)
                       and all(re.fullmatch(r"[0-9a-f]{16}", v or "") for v in (row.span, row.parent))):
        return None
    return dict(trace=row.trace, id=row.span, parent=row.parent, operation="queue.reconcile",
                at=row.at, duration_ms=row.duration_ms, result="ok" if row.trace_ok else "error")
