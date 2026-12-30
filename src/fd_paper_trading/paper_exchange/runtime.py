"""Single-writer scheduling for one local practice venue.

APScheduler owns the timers. Trading work resumes from durable cursors,
while independent wallet checks run through the transactional work queue.
"""

import asyncio
import logging
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

import asyncpg
from apscheduler.events import EVENT_JOB_MAX_INSTANCES, EVENT_JOB_MISSED
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import supervision, vault_runtime as vault
from .work_store import LEADER as _LEADER
from .deployment import trial_enabled, verify_workspace
from .tape import TRIAL_QUOTES
from .writer_epoch import job_epoch

log = logging.getLogger(__name__)


class LeadershipBusy(RuntimeError):
    """The database already has an elected API process."""


@dataclass
class Cycle:
    interval: int
    at: int | None = None
    last_ok: int | None = None
    duration_ms: int = 0
    max_duration_ms: int = 0
    max_start_gap_ms: int = 0
    overruns: int = 0
    processed: int | None = None
    runs: int = 0
    failures: int = 0
    failed: int = 0
    skipped: int = 0
    running: bool = False
    streak: int = 0
    retry_at: int = 0

    def status(self, active, started, now):
        if not active:
            return "stopped"
        if self.failed:
            return "error"
        if now - max(self.at or started, self.retry_at) > self.interval * 3 + 10:
            return "delayed"
        return "starting" if self.at is None else "ok"


class Runtime:
    def __init__(self, app):
        self.app = app
        self.state = app.state
        self.trial_quotes = getattr(self.state.exchange_tape, "name", None) == TRIAL_QUOTES
        self.recording = self.state.public_quotes or self.trial_quotes
        self.metrics = app.state.telemetry
        self.cycles = {"settlement": Cycle(self.state.exchange_tape.tick), "accounting": Cycle(2),
                       "queue_retention": Cycle(10),
                       "webhooks": Cycle(2), "supervision": Cycle(5)}
        if vault.enabled():
            expected = "public" if self.state.public_quotes else "practice"
            if os.getenv("FD_EXCHANGE_VAULT") != expected:
                raise ValueError("Vault scope does not match this local instance")
            self.cycles["credentials"] = Cycle(vault.REFRESH)
        if getattr(self.state, "trial", None):
            self.cycles["privacy_retention"] = Cycle(3600)
        if vault.enabled() or os.getenv("FD_SANDBOX_OKX_OWNER"):
            self.cycles["demo_cleanup"] = Cycle(15)
        if self.recording:
            self.cycles.update(publish=Cycle(1), retention=Cycle(60))
        if self.state.public_quotes:
            self.cycles.update(comparisons=Cycle(10), references=Cycle(60))
            if vault.enabled() or os.getenv("FD_VENUE_ACCOUNTS_FILE"):
                self.cycles["venue"] = Cycle(10)
        self.streams = None
        if vault.enabled() or "venue" in self.cycles or any(
            os.getenv(f"FD_SANDBOX_{v}_STREAM") == "1" for v in ("OKX", "BINANCE")
        ):
            from .venue_streams import Streams

            self.streams = Streams(self)
            self.cycles["private_streams"] = Cycle(5)
        self.scheduler = None
        self.started = None
        self._active = set()
        self._last_start = {}
        self._leased = set()
        self._retiring = None
        self._connection = None
        self._acquiring = asyncio.Lock()
        self.lease = None
        self.on_loss = None
        self.retired = False

    @property
    def leader(self):
        return self._connection is not None and not self._connection.is_closed()

    def _lost(self, connection):
        if self._connection is not connection:
            return
        self._connection = self.lease = None
        if self.on_loss is not None:
            # Retire this process. Let a fresh instance with new sessions and
            # no execution grants compete for the database, without failback.
            self.retired = True
            self.on_loss()
        if self.scheduler is None:
            return
        if "credentials" in self.cycles:
            vault.clear()
        log.error("Scheduler lost its database lock. Stopping work until reconnected.")
        for task in self._leased:
            task.cancel()
        self._retiring = asyncio.gather(*self._leased, return_exceptions=True)

    async def _claim(self):
        async with self._acquiring:
            if self.leader:
                return
            if self._connection is not None:
                self._lost(self._connection)
            if self._retiring is not None:
                await asyncio.shield(self._retiring)
                self._retiring = None
            if self.retired:
                raise LeadershipBusy("Scheduler retired")
            url = self.state.db.engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
            conn = await asyncpg.connect(url, timeout=5, command_timeout=5)
            try:
                if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", _LEADER):
                    raise LeadershipBusy("This practice database already has an active scheduler")
                from .migrate import HEAD, HEALTHY_SCHEMA

                if not await conn.fetchval(f"""
                    SELECT {HEALTHY_SCHEMA} AND EXISTS (SELECT FROM exchange_venue, exchange_schema_version
                                   WHERE id=1 AND source=$1 AND version_num=$2 AND trial_mode=$3
                                     AND (NOT trial_mode OR source='local_synthetic'))
                """, self.state.db.exchange_source, HEAD, trial_enabled()):
                    raise RuntimeError("Incompatible venue source or schema")
                # Standby skips init_db. Check the same pin on the connection
                # holding the election lock before starting any work.
                verify_workspace(await conn.fetchval("SELECT workspace_id FROM exchange_venue WHERE id=1"))
                lease = uuid4()
                # Publishing the lease and fencing the old writer are one
                # transaction. An outgoing commit either finishes first or
                # sees a different epoch and rolls back all staged changes.
                async with conn.transaction():
                    await conn.execute("""
                        INSERT INTO exchange_work.writer(singleton, lease) VALUES(TRUE, $1)
                        ON CONFLICT(singleton) DO UPDATE SET lease=EXCLUDED.lease
                    """, lease)
                    if trial_enabled():
                        from .trial_policy import ensure_trial_quotes

                        await ensure_trial_quotes(conn, self.trial_quotes)
                    await supervision.elect(conn, lease, self.state.accounting_worker)
                if self.scheduler and self.recording:
                    await self.state.exchange_tape.restore(self.app)
                conn.add_termination_listener(self._lost)
            except BaseException:
                await conn.close(timeout=3)
                raise
            self._connection, self.lease = conn, lease

    async def wait_for_leadership(self, interval=2.0):
        """Wait before opening HTTP or starting any other background service."""
        waiting = False
        while not self.retired:
            try:
                await self._claim()
                return
            except (LeadershipBusy, OSError, TimeoutError, asyncpg.PostgresConnectionError) as exc:
                if isinstance(exc, LeadershipBusy) and not waiting:
                    log.warning("Standby waiting for scheduler leadership")
                    waiting = True
                await asyncio.sleep(interval)
        raise LeadershipBusy("Scheduler retired")

    async def start(self):
        if self.scheduler:
            return
        await self._claim()
        try:
            if self.recording:
                await self.state.exchange_tape.start(self.app)
            self.started = self.state.exchange_clock()
            self._last_start.clear()
            self.scheduler = AsyncIOScheduler(timezone=UTC)
            self.scheduler.add_listener(self._skip, EVENT_JOB_MAX_INSTANCES | EVENT_JOB_MISSED)
            for name, job in self.cycles.items():
                self.scheduler.add_job(
                    self.run, "interval", seconds=job.interval, args=[name], id=name,
                    next_run_time=datetime.now(UTC), max_instances=1, coalesce=True, misfire_grace_time=None,
                )
            self.scheduler.start()
        except BaseException:
            await self.stop()
            raise

    async def stop(self):
        scheduler, self.scheduler = self.scheduler, None
        if self.streams:
            await self.streams.stop()
        if scheduler and scheduler.running:
            scheduler.pause()
            # Finish the current transaction before releasing leadership. A
            # cancelled, incomplete unit of work is rolled back by its session.
            if self._active:
                _, unfinished = await asyncio.wait(self._active.copy(), timeout=8)
                for task in unfinished:
                    task.cancel()
                await asyncio.gather(*unfinished, return_exceptions=True)
            scheduler.shutdown(wait=False)
            await asyncio.sleep(0)
        try:
            if self.recording and (scheduler or self._connection):
                await self.state.exchange_tape.stop()
        finally:
            if "credentials" in self.cycles:
                vault.clear()
            if self._connection:
                connection, self._connection, self.lease = self._connection, None, None
                await connection.close(timeout=3)

    def _skip(self, event):
        self.cycles[event.job_id].skipped += 1
        self.metrics.skips.labels(event.job_id).inc()

    async def _invoke(self, name, now):
        state, tape = self.state, self.state.exchange_tape
        if name == "supervision":
            connection, lease = self._connection, self.lease
            try:
                healthy = not set(self.snapshot()["alerts"]).difference({"supervision"})
                if not await supervision.heartbeat(connection, lease, healthy):
                    raise RuntimeError("Lost leadership")
            except Exception:
                # A half-open TCP connection must not leave admission enabled.
                self._lost(connection)
                connection.terminate()
                raise
            return 1, 0
        if name == "privacy_retention":
            from .trial_privacy import purge

            async with state.db.session_factory.begin() as db:
                return await purge(db), 0
        if name == "queue_retention":
            return await supervision.maintain(state), 0
        if name == "credentials":
            return await vault.refresh(state.public_quotes)
        if name == "demo_cleanup":
            from .demo_rehearsal import recover

            return await recover(state)
        if name == "private_streams":
            return await self.streams.reconcile()
        if name == "venue":
            from .venue_plans import sweep

            return await sweep(state)
        if name == "settlement":
            return await state.exchange_sweeper.sweep()
        if name == "webhooks":
            from .webhooks import sweep

            return await sweep(state)
        if name == "accounting":
            count = await state.exchange_accounting.sweep()
            return count, state.exchange_accounting.last_failures
        if name == "publish":
            return await tape.publish(self.app, now), 0
        if name == "comparisons":
            await tape.data.refresh_comparisons()
            return len(tape.data.comparisons), 0
        if name == "references":
            if not await tape.data.refresh_references(now):
                self.cycles[name].retry_at = now + 300
            return len(tape.data.references), 0
        if name == "retention":
            async with state.db.session_factory.begin() as session:
                await tape.prune(session, now)
            return len(tape.latest), 0
        raise ValueError("Unknown exchange job")

    async def run(self, name):
        job = self.cycles[name]
        now = self.state.exchange_clock()
        if not self.scheduler or job.running or now < job.retry_at:
            return
        job.running = True
        job.retry_at = 0
        task = asyncio.current_task()
        self._active.add(task)
        start = monotonic()
        previous = self._last_start.get(name)
        if previous is not None:
            job.max_start_gap_ms = max(job.max_start_gap_ms, round((start - previous) * 1000))
        self._last_start[name] = start
        count, failures = None, 0
        try:
            with self.metrics.operation("job." + name) as span:
                await self._claim()
                self._leased.add(task)
                with job_epoch(self):
                    count, failures = await self._invoke(name, now)
                if failures:
                    span.set_attribute("result", "error")
        except asyncio.CancelledError:
            if not self.scheduler or self.leader:
                raise
            failures = 1
        except Exception as exc:
            failures = 1
            if not job.streak or job.streak % 30 == 0:
                log.warning("Exchange job %s failed (%s)", name, type(exc).__name__)
        finally:
            self._leased.discard(task)
            self._active.discard(task)
            job.running = False
        job.at = self.state.exchange_clock()
        elapsed = monotonic() - start
        job.duration_ms = round(elapsed * 1000)
        job.max_duration_ms = max(job.max_duration_ms, job.duration_ms)
        job.overruns += int(elapsed >= job.interval)
        job.processed, job.failed = count, failures
        job.runs += 1
        job.failures += failures
        if failures:
            job.streak += 1
            self.metrics.faults.labels(name).inc(failures)
            if name == "comparisons":
                job.retry_at = job.at + min(10 * 2 ** min(job.streak, 5), 300)
        else:
            if job.streak:
                log.info("Exchange job %s recovered", name)
            job.streak = 0
            job.last_ok = job.at
            self.metrics.healthy.labels(name).set(job.at)

    def snapshot(self):
        state, now = self.state, self.state.exchange_clock()
        active = bool(self.scheduler and self.scheduler.running)
        jobs = {
            name: dict(asdict(job), status=job.status(active, self.started, now))
            for name, job in self.cycles.items()
        }
        alerts = [name for name, job in jobs.items() if job["status"] in ("delayed", "error")]
        if active and not self.leader:
            alerts.append("lease")
        feed_observed = active and self.recording and now - self.started > 15
        feeds = {}
        if active and self.trial_quotes:
            feeds = state.exchange_tape.feed_health(now)
            if feed_observed:
                alerts.extend("feed:" + name for name, counts in feeds.items()
                              if counts["expected"] and not counts["fresh"])
        elif feed_observed:
            from .public_data import CRYPTO
            tape = state.exchange_tape
            if not any(s in tape.latest and tape.frame(s, now).tradable for s in CRYPTO):
                alerts.append("feed")
        queues = {"research": state.exchange_lab.runs, "archive": state.exchange_lab.reads,
                  "scan": state.exchange_workshop, "preview": state.exchange_workshop.previews,
                  "assistant": state.exchange_assistant}
        compute = {name: {"busy": len(queue.pending), "capacity": queue.capacity} for name, queue in queues.items()}
        return dict(started=self.started, active=active, leader=self.leader, jobs=jobs,
                    alerts=alerts, compute=compute, cache=state.exchange_feed.stats(), feed_observed=feed_observed,
                    feeds=feeds)
