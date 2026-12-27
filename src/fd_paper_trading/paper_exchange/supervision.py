"""Durable service health for the elected producer, competing workers and a read-only observer."""
import re

from sqlalchemy import text

from .health_codes import LAG, REASONS as REASONS
from .work_store import LEADER

# The one-key PostgreSQL advisory lock is split into two unsigned 32-bit parts.
_LOCK = f"""locktype='advisory' AND granted AND mode='ExclusiveLock'
    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
    AND classid={LEADER >> 32} AND objid={LEADER & 0xffffffff} AND objsubid=1"""
TIMEOUT = 30


async def elect(connection, lease, external):
    # This statement must run on the session actually holding the advisory lock.
    if not await connection.fetchval(f"""
        INSERT INTO exchange_work.pulse(service, lease, seen, healthy, external)
        SELECT 'api', $1, clock_timestamp(), TRUE, $2
        WHERE EXISTS (SELECT FROM pg_locks WHERE {_LOCK} AND pid=pg_backend_pid())
        ON CONFLICT (service) DO UPDATE SET lease=EXCLUDED.lease, seen=EXCLUDED.seen,
            healthy=TRUE, external=EXCLUDED.external RETURNING TRUE
    """, lease, external):
        raise RuntimeError("Scheduler lock required")


async def heartbeat(connection, lease, healthy):
    return await connection.fetchval(f"""
        UPDATE exchange_work.pulse SET seen=clock_timestamp(), healthy=$2
        WHERE service='api' AND lease=$1
        AND EXISTS (SELECT FROM pg_locks WHERE {_LOCK} AND pid=pg_backend_pid())
        RETURNING TRUE
    """, lease, healthy)


async def worker_pulse(state, worker, processed, failed, sample):
    # A clean idle poll does not erase the last failure or replace the last
    # completed trace. Fixed-size fields only, irrespective of wallet count.
    fields = {"trace": None, "span": None, "parent": None, "duration_ms": None}
    if sample:
        fields.update({k: sample[k] for k in fields})
    async with state.db.session_factory.begin() as db:
        await db.execute(text("""
            INSERT INTO exchange_work.pulse AS p
                (service, lease, seen, healthy, external, processed, failed, trace, span, parent, duration_ms,
                 completed_at, trace_ok)
            VALUES ('worker', :worker, clock_timestamp(), :ok, :external, :processed, :failed,
                    :trace, :span, :parent, :duration_ms, clock_timestamp(), :trace_ok)
            ON CONFLICT (service) DO UPDATE SET seen=EXCLUDED.seen, lease=EXCLUDED.lease,
                healthy=CASE WHEN EXCLUDED.processed=0 THEN p.healthy ELSE EXCLUDED.healthy END,
                external=EXCLUDED.external, processed=p.processed+EXCLUDED.processed,
                failed=p.failed+EXCLUDED.failed, trace=coalesce(EXCLUDED.trace,p.trace),
                span=coalesce(EXCLUDED.span,p.span), parent=coalesce(EXCLUDED.parent,p.parent),
                duration_ms=coalesce(EXCLUDED.duration_ms,p.duration_ms),
                completed_at=CASE WHEN EXCLUDED.trace IS NULL THEN p.completed_at ELSE EXCLUDED.completed_at END,
                trace_ok=coalesce(EXCLUDED.trace_ok,p.trace_ok)
        """), dict(fields, worker=worker, ok=not failed, processed=processed,
                   failed=failed, external=state.accounting_worker,
                   trace_ok=None if not sample else not sample["failed"]))


async def prune(db):
    # PgQueuer log entries have no payloads or exception text. Keep a bounded
    # cleanup transaction even after an outage.
    await db.execute(text("""
        DELETE FROM exchange_work.fd_pgqueuer_log WHERE id IN (
            SELECT id FROM exchange_work.fd_pgqueuer_log WHERE created < now() - interval '7 days'
            ORDER BY id LIMIT 2000
        )
    """))


async def summary(db, *, include_leader=False):
    # The observer can see the lock holder, but cannot read the private pulse
    # table. The identifier is for comparing samples in memory only.
    leader = f", (SELECT pid FROM pg_locks WHERE {_LOCK} LIMIT 1) AS leader" if include_leader else ""
    row = (await db.execute(text(f"SELECT *{leader} FROM exchange_work.health"))).mappings().one()
    alerts = []
    if not row.elected or not row.api_ok or row.api_age is None or not 0 <= row.api_age <= TIMEOUT:
        alerts.append("scheduler")
    if (not row.worker_ok or row.worker_age is None or not 0 <= row.worker_age <= TIMEOUT
            or (row.elected and row.external is not None and row.external != row.separate)):
        alerts.append("worker")
    if row.age > LAG or row.age < 0:
        alerts.append("queue")
    if row.difference:
        alerts.append("reconciliation")
    if row.recovery:
        alerts.append("recovery")
    result = dict(external=bool(row.external if row.elected else row.separate), api_age=row.api_age, worker_age=row.worker_age,
                  depth=row.depth, oldest=row.age, processed=row.processed or 0, failed=row.failed or 0, alerts=alerts)
    if include_leader:
        result["leader"] = row.leader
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
