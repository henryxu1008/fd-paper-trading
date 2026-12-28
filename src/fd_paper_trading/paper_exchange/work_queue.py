"""Durable, coalesced wallet checks. Trading instructions are never accepted by this queue."""
from datetime import timedelta
from time import monotonic
from uuid import UUID

from asyncpg import PostgresError
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from . import supervision
from .work_store import AUDIT, STALE, TASKS, WORKERS, queries

BATCH = 20
PUBLISH_PAGE = 128
PUBLISH_SECONDS = 1.0
MAX_BACKLOG = 512
_CARRIER = TraceContextTextMapPropagator()


async def _store(session):
    # Start the SQLAlchemy transaction before borrowing its asyncpg transport.
    # Also exclude an offline schema rollback until this transaction ends.
    if not await session.scalar(text("SELECT pg_try_advisory_xact_lock_shared(:key)"), {"key": WORKERS}):
        raise RuntimeError("Venue migration in progress")
    return await queries(await session.connection())


async def publish(state, *, low_water=MAX_BACKLOG):
    """Fill available capacity within a time budget; keep worker transactions independent."""
    now = state.exchange_clock()
    deadline = monotonic() + PUBLISH_SECONDS
    with state.telemetry.operation("queue.publish"):
        carrier = {}
        _CARRIER.inject(carrier)
        async with state.db.session_factory.begin() as session:
            queue = await _store(session)
            # Serialize only producers, without blocking workers or manual reports.
            if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": WORKERS + 1}):
                return 0
            depth = await session.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer"))
            if depth >= low_water:
                return 0
            capacity = MAX_BACKLOG - depth
            accepted = 0
            while capacity > 0 and (not accepted or monotonic() < deadline):
                size = min(capacity, PUBLISH_PAGE)
                owners = (await session.scalars(text("""
                    SELECT user_id FROM exchange_work.wallet_schedule
                    WHERE NOT queued AND (changed OR due_at <= :now OR checked_at > :now)
                    ORDER BY due_at, user_id LIMIT :size
                """), {"now": now, "size": size})).all()
                if not owners:
                    break
                ids = await queue.enqueue(
                    [AUDIT] * len(owners), [uid.bytes for uid in owners], priority=[0] * len(owners),
                    dedupe_key=[str(uid) for uid in owners], on_conflict="skip",
                    headers=[{"traceparent": carrier["traceparent"]} for _ in owners],
                )
                added = sum(key is not None for key in ids)
                accepted += added
                capacity -= added
                if not added or len(owners) < size:
                    break
            return accepted


def _context(headers):
    value = (headers or {}).get("traceparent")
    # Ignore all other headers, including baggage and trace state.
    return _CARRIER.extract({"traceparent": value} if isinstance(value, str) else {}, context=Context())


async def consume(state, worker):
    # A contender can commit between the repeatable-read snapshot and the
    # dequeue. Retry only a transaction PostgreSQL has explicitly aborted.
    for attempt in range(3):
        try:
            return await _consume(state, worker)
        except (DBAPIError, PostgresError) as exc:
            code = getattr(getattr(exc, "orig", exc), "sqlstate", None)
            if attempt == 2 or code not in ("40001", "40P01"):
                raise


async def _consume(state, worker):
    """Commit claim, accounting checkpoint and PgQueuer acknowledgement together.

    SKIP LOCKED keeps a competing worker out even for a long-running replay.
    A dead connection rolls back the claim along with its uncommitted results.
    """
    async with state.db.session_factory.begin() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        queue = await _store(session)
        jobs = await queue.dequeue(1, TASKS, worker, None, STALE)
        if not jobs:
            return None
        job, started = jobs[0], monotonic()
        context = _context(job.headers)
        failed = False
        with state.telemetry.operation("queue.reconcile", context=context) as span:
            try:
                async with session.begin_nested():
                    if job.entrypoint != AUDIT or not job.payload or len(job.payload) != 16:
                        raise ValueError("Invalid task")
                    await state.exchange_accounting.reconcile(session, UUID(bytes=job.payload))
                    await session.flush()
            except Exception:
                # No exception text, traceback, query arguments or identifiers
                # go into the queue log or the observer.
                span.set_attribute("result", "error")
                failed = True
            if failed and job.attempts < 3:
                await queue.retry_job(job, timedelta(seconds=5 * 2**job.attempts), None)
            else:
                # The ledger cursor still makes an exhausted wallet eligible
                # on the next producer pass. Never advance it after a failure.
                await queue.log_jobs([(job, "exception" if failed else "successful", None)])
            await supervision.record_attempt(session, worker, failed)
            current = span.get_span_context()
            parent = trace.get_current_span(context).get_span_context()
            return dict(failed=failed, trace=trace.format_trace_id(current.trace_id),
                        span=trace.format_span_id(current.span_id),
                        parent=trace.format_span_id(parent.span_id) if parent.is_valid else None,
                        duration_ms=round((monotonic() - started) * 1000))


async def drain(state, worker=None, *, limit=BATCH, seconds=None):
    worker = worker or state.exchange_accounting.worker_id
    deadline = monotonic() + seconds if seconds is not None else None
    count = failures = 0
    last = None
    for _ in range(limit):
        if count and deadline is not None and monotonic() >= deadline:
            break
        result = await consume(state, worker)
        if result is None:
            break
        count += 1
        failures += int(result["failed"])
        last = result
    await supervision.worker_pulse(state, worker, count, failures, last)
    return count, failures
