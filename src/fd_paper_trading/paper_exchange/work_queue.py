"""Durable, coalesced wallet checks. Trading instructions are never accepted by this queue."""
import asyncio
import logging
from datetime import timedelta
from random import uniform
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
PAGE_SECONDS = 5.0
PUBLISH_PAGE = 128
PUBLISH_SECONDS = 1.0
MAX_BACKLOG = 512
CHANGE_LEAD_SECONDS = 30
_CARRIER = TraceContextTextMapPropagator()
log = logging.getLogger(__name__)


async def has_work(guard):
    """An empty queue needs no claim. Leave all eligibility decisions to PgQueuer."""
    return await guard.scalar(text("SELECT EXISTS (SELECT FROM exchange_work.fd_pgqueuer)"))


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
            # One bounded scan per refill, even when the queue is empty.
            # Unlike strict changed-first priority a finite lead lets old
            # periodic checks catch up during continuous trading.
            # Let PostgreSQL plan an anti join instead of projecting the
            # view's per-wallet "queued" flag.
            await supervision.prepare_schedule_scan(session)
            candidates = (await session.scalars(text("""
                SELECT s.user_id FROM exchange_work.wallet_schedule AS s
                WHERE (changed OR due_at <= :now OR checked_at > :now)
                    AND NOT EXISTS (SELECT FROM exchange_work.fd_pgqueuer AS q
                                    WHERE q.dedupe_key = s.user_id::text)
                ORDER BY due_at - CASE WHEN changed THEN :lead ELSE 0 END, due_at, s.user_id
                LIMIT :size
            """), {"now": now, "size": capacity, "lead": CHANGE_LEAD_SECONDS})).all()
            accepted = 0
            for offset in range(0, len(candidates), PUBLISH_PAGE):
                if offset and monotonic() >= deadline:
                    break
                owners = candidates[offset:offset + PUBLISH_PAGE]
                ids = await queue.enqueue(
                    [AUDIT] * len(owners), [uid.bytes for uid in owners], priority=[0] * len(owners),
                    dedupe_key=[str(uid) for uid in owners], on_conflict="skip",
                    headers=[{"traceparent": carrier["traceparent"]} for _ in owners],
                )
                added = sum(key is not None for key in ids)
                accepted += added
            return accepted


def _context(headers):
    value = (headers or {}).get("traceparent")
    # Ignore all other headers, including baggage and trace state.
    return _CARRIER.extract({"traceparent": value} if isinstance(value, str) else {}, context=Context())


def _conflict(exc):
    return (isinstance(exc, (DBAPIError, PostgresError))
            and getattr(getattr(exc, "orig", exc), "sqlstate", None) in ("40001", "40P01"))


class ClaimConflict(Exception):
    """The queue changed before any job was claimed, so no receipt is due."""


class SplitBatch(Exception):
    """A multi-wallet transaction rolled back. Reclaim jobs individually to isolate the error."""


def _owner(job):
    if job.entrypoint != AUDIT or not job.payload or len(job.payload) != 16:
        raise ValueError("Invalid task")
    return UUID(bytes=job.payload)


def _sample(span, context, started, failed):
    current = span.get_span_context()
    parent = trace.get_current_span(context).get_span_context()
    return dict(failed=failed, trace=trace.format_trace_id(current.trace_id),
                span=trace.format_span_id(current.span_id),
                parent=trace.format_span_id(parent.span_id) if parent.is_valid else None,
                duration_ms=round((monotonic() - started) * 1000))


async def _page(state, session, queue, worker, jobs):
    """Only persistent consumers batch. The receipt and all reports commit together."""
    started = monotonic()
    owners = [_owner(job) for job in jobs]
    if len(set(owners)) != len(owners):
        raise ValueError("Duplicate owner")
    accounting = state.exchange_accounting
    inputs = await accounting.prefetch(session, owners)
    for job, owner in zip(jobs, owners, strict=True):
        context = _context(job.headers)
        with state.telemetry.operation("queue.reconcile", context=context) as span:
            await accounting.reconcile(session, owner, flat=inputs.get(owner))
    await session.flush()
    await queue.log_jobs([(job, "successful", None) for job in jobs])
    await supervision.record_attempt(session, worker, False, processed=len(jobs))
    return dict(_sample(span, context, started, False), processed=len(jobs))


async def consume(state, worker, *, page_size=1):
    # A contender can commit between the repeatable-read snapshot and the
    # dequeue. Retry only a transaction PostgreSQL has explicitly aborted.
    for attempt in range(3):
        try:
            return await _consume(state, worker, retry_conflict=attempt < 2, page_size=page_size)
        except (DBAPIError, PostgresError, ClaimConflict) as exc:
            busy = isinstance(exc, ClaimConflict)
            if not busy and not _conflict(exc):
                raise
            state.telemetry.conflicts.labels("claim" if busy else "transaction").inc()
            if attempt == 2:
                raise
            # Desynchronise independent consumers after closing the aborted
            # transaction. Never sleep with a pooled connection checked out.
            await asyncio.sleep(uniform(.002, .012) * 2**attempt)


async def _claim(queue, worker, page_size):
    try:
        return await queue.dequeue(page_size, TASKS, worker, None, STALE)
    except (DBAPIError, PostgresError) as exc:
        if _conflict(exc):
            raise ClaimConflict from exc
        raise


async def _consume(state, worker, *, retry_conflict=False, page_size=1):
    """Commit claim, accounting checkpoint and PgQueuer acknowledgement together.

    SKIP LOCKED keeps a competing worker out even for a long-running replay.
    A dead connection rolls back the claim along with its uncommitted results.
    """
    async with state.db.session_factory.begin() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        queue = await _store(session)
        # Leave sparse queues to independent consumers. This is only a hint;
        # PgQueuer still owns ordering, SKIP LOCKED, eligibility and receipts.
        if page_size > 1 and not await session.scalar(text(
            "SELECT EXISTS (SELECT FROM exchange_work.fd_pgqueuer OFFSET :offset)"
        ), {"offset": page_size - 1}):
            page_size = 1
        # A large history must not pin other wallets to its replay. Bound
        # the multi-claim through acknowledgement, outside transaction exit
        # so that timeout always rolls back before a fresh individual claim.
        try:
            async with asyncio.timeout(PAGE_SECONDS if page_size > 1 else None):
                jobs = await _claim(queue, worker, page_size)
                if len(jobs) > 1:
                    with state.telemetry.operation("queue.batch"):
                        return await _page(state, session, queue, worker, jobs)
        except ClaimConflict:
            raise
        except Exception as exc:
            if page_size == 1:
                raise
            if _conflict(exc):
                state.telemetry.conflicts.labels("transaction").inc()
            # Do not acknowledge or charge failed attempts to innocent
            # neighbors. Start the original per-wallet flow from scratch.
            raise SplitBatch from exc
        if not jobs:
            return None
        job, started = jobs[0], monotonic()
        context = _context(job.headers)
        failed = False
        with state.telemetry.operation("queue.reconcile", context=context) as span:
            try:
                async with session.begin_nested():
                    await state.exchange_accounting.reconcile(session, _owner(job))
                    await session.flush()
            except Exception as exc:
                # Rolling back a savepoint cannot refresh a repeatable-read
                # snapshot. Retry the entire claim before deferring the job.
                if retry_conflict and _conflict(exc):
                    raise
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
            return _sample(span, context, started, failed)


async def drain(state, worker=None, *, limit=BATCH, seconds=None, defer_busy=False):
    worker = worker or state.exchange_accounting.worker_id
    deadline = monotonic() + seconds if seconds is not None else None
    count = failures = 0
    last = None
    batch = defer_busy and state.accounting_worker and seconds is None
    while count < limit:
        if count and deadline is not None and monotonic() >= deadline:
            break
        try:
            if batch:
                result = await consume(state, worker, page_size=min(BATCH, limit - count))
            else:
                result = await consume(state, worker)
        except SplitBatch as exc:
            reason = "timeout" if isinstance(exc.__cause__, TimeoutError) else "error"
            log.warning("Reconciliation page rolled back (%s), retrying individual jobs", reason)
            batch = False
            continue
        except ClaimConflict:
            # No job entered this transaction. Allow a persistent consumer
            # to end its batch and re-poll, while manual probes report busy.
            if defer_busy:
                break
            raise
        if result is None:
            break
        count += result.get("processed", 1)
        failures += int(result["failed"])
        last = result
    # Each lane retains separate receipt counters but shares its process identity
    # with the idle guard. A four-lane process must never attest four builds.
    await supervision.worker_pulse(state, state.exchange_accounting.worker_id, count, failures, last)
    return count, failures
