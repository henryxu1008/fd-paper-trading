"""Durable, coalesced wallet checks. Trading instructions are never accepted by this queue."""
from datetime import timedelta
from time import monotonic
from uuid import UUID, uuid4

from asyncpg import PostgresError
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from sqlalchemy import String, cast, column, or_, select, table, text
from sqlalchemy.exc import DBAPIError

from .accounting import REFRESH, Reconciliation
from .catalogue import DAY
from .models import Wallet
from .work_store import AUDIT, STALE, TASKS, WORKERS, queries

BATCH = 20
MAX_BACKLOG = 512
_CARRIER = TraceContextTextMapPropagator()


async def _store(session):
    # Start the SQLAlchemy transaction before borrowing its asyncpg transport.
    # Also exclude an offline schema rollback until this transaction ends.
    if not await session.scalar(text("SELECT pg_try_advisory_xact_lock_shared(:key)"), {"key": WORKERS}):
        raise RuntimeError("Venue migration in progress")
    return await queries(await session.connection())


async def publish(state):
    """Publish a bounded page of due wallets. A busy wallet has at most one outstanding check."""
    now = state.exchange_clock()
    queued = table("fd_pgqueuer", column("dedupe_key"), schema="exchange_work")
    r = Reconciliation
    due = (select(Wallet.user_id).outerjoin(r, r.user_id == Wallet.user_id)
           .where(or_(r.user_id.is_(None), r.sequence != Wallet.sequence,
                      r.checked_at < now - now % DAY, r.checked_at <= now - REFRESH, r.checked_at > now),
                  ~select(queued.c.dedupe_key).where(queued.c.dedupe_key == cast(Wallet.user_id, String)).exists())
           .order_by(r.checked_at.asc().nulls_first(), Wallet.user_id))
    with state.telemetry.operation("queue.publish"):
        carrier = {}
        _CARRIER.inject(carrier)
        async with state.db.session_factory.begin() as session:
            queue = await _store(session)
            # Serialize only producers, without blocking workers or manual reports.
            if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": WORKERS + 1}):
                return 0
            depth = await session.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer"))
            capacity = min(BATCH, MAX_BACKLOG - depth)
            if capacity <= 0:
                return 0
            owners = (await session.scalars(due.limit(capacity))).all()
            if not owners:
                return 0
            ids = await queue.enqueue(
                [AUDIT] * len(owners), [uid.bytes for uid in owners], priority=[0] * len(owners),
                dedupe_key=[str(uid) for uid in owners], on_conflict="skip",
                headers=[{"traceparent": carrier["traceparent"]} for _ in owners],
            )
            return sum(key is not None for key in ids)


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
            current = span.get_span_context()
            parent = trace.get_current_span(context).get_span_context()
            return dict(failed=failed, trace=trace.format_trace_id(current.trace_id),
                        span=trace.format_span_id(current.span_id),
                        parent=trace.format_span_id(parent.span_id) if parent.is_valid else None,
                        duration_ms=round((monotonic() - started) * 1000))


async def drain(state, worker=None):
    from .supervision import worker_pulse

    worker = worker or uuid4()
    count = failures = 0
    last = None
    for _ in range(BATCH):
        result = await consume(state, worker)
        if result is None:
            break
        count += 1
        failures += int(result["failed"])
        last = result
    await worker_pulse(state, worker, count, failures, last)
    return count, failures
