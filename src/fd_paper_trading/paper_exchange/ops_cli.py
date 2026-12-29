"""Dedicated local worker, independent observer and offline migration entrypoints."""
import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import text

from .. import venue_loop
from ..persistence.base import create_database, is_local_paper_database
from . import migrate
from .ops_identity import read_venue
from .work_store import WORKERS


async def worker(database, source, *, once=False, lanes=1, clock=None, stop=None):
    from . import supervision
    from .accounting import Accounting
    from .telemetry import Telemetry
    from .work_queue import drain, has_work

    # No web application, security keys, trading client or scheduling loop.
    if lanes not in range(1, 9) or (once and lanes != 1):
        raise ValueError("One to eight consumers, or one for a single batch")
    state = SimpleNamespace(db=database, exchange_clock=clock or (lambda: int(time.time())), accounting_worker=True,
                            exchange_tape=SimpleNamespace(name=source), telemetry=Telemetry())
    state.exchange_accounting = Accounting(SimpleNamespace(state=state))
    ready = asyncio.Event()
    waiting = 0

    # Independent queue receipts, sessions and audit_totals rows per lane.
    async def consume():
        nonlocal waiting
        ident = uuid4()
        count = 0
        while stop is None or not stop.is_set():
            if lanes > 1 and not count:
                waiting += 1
                try:
                    await ready.wait()
                finally:
                    waiting -= 1
                if stop is not None and stop.is_set():
                    return
            count, failures = await drain(state, ident, defer_busy=not once)
            if once:
                print(json.dumps(dict(processed=count, failed=failures)))
                return 2 if failures else 0
            if not count and lanes == 1:
                await asyncio.sleep(2)

    try:
        async with database.engine.connect() as guard:
            # Hold a shared lock for the process lifetime, including while
            # idle. A migration lock is exclusive. Avoid idle transactions.
            await guard.execution_options(isolation_level="AUTOCOMMIT")
            await guard.execute(text("SELECT pg_advisory_lock_shared(:key)"), {"key": WORKERS})
            try:
                if await migrate.current(guard) != migrate.HEAD:
                    raise RuntimeError("Unsupported venue schema")
                await read_venue(guard, source)
                if once:
                    return await consume()
                async with asyncio.TaskGroup() as group:
                    for _ in range(lanes):
                        group.create_task(consume())
                    # Register initial waiters before the first probe.
                    await asyncio.sleep(0)
                    while stop is None or not stop.is_set():
                        if lanes == 1:
                            await guard.execute(text("SELECT 1"))
                            await asyncio.sleep(1)
                            continue
                        # Reuse the migration guard for the process-wide
                        # probe. A broken guard still cancels the task group.
                        if await has_work(guard):
                            ready.set()
                            ready = asyncio.Event()
                        elif waiting:
                            # Preserve a prior failure and trace. Do not
                            # report an idle poll while every lane is busy.
                            await supervision.worker_pulse(state, state.exchange_accounting.worker_id, 0, 0, None)
                        await asyncio.sleep(.5)
                    ready.set()  # let parked lanes observe normal shutdown
                return 0
            finally:
                # Never return a session-level advisory lock to the SQLAlchemy pool.
                await guard.invalidate()
    finally:
        state.telemetry.provider.shutdown()


async def run(database, source, args):
    if args.operation == "worker":
        return await worker(database, source, once=args.once, lanes=getattr(args, "lanes", 1))
    if args.operation == "observe":
        from .observer import watch

        return await watch(database, source, once=args.once, port=args.metrics_port)
    if args.operation == "soak":
        from .soak import observe

        return await observe(database, source, target=args.target, release=args.release, path=args.report,
                             duration=args.duration_seconds, interval=args.interval_seconds)
    async with database.engine.begin() as connection:
        if args.operation in ("rehearse", "rollback"):
            plan = await migrate.rollback_plan(connection, source, args.target)
            print(json.dumps(dict(operation=args.operation, preflight=plan)), flush=True)
            execute = migrate.rehearse if args.operation == "rehearse" else migrate.rollback
            revision = await execute(connection, source, args.target)
        elif args.operation == "status":
            revision = await migrate.current(connection)
            workspace = await read_venue(connection, source, legacy=revision != migrate.HEAD)
            if revision == migrate.HEAD:
                print(json.dumps(dict(operation=args.operation, revision=revision, workspace_id=str(workspace))))
                return 0
        else:
            revision = await migrate.migrate(connection, source)
    print(json.dumps(dict(operation=args.operation, revision=revision)))
    return 0


async def _serve(url, source, args):
    database = create_database(url, pool_size=max(3, args.lanes + 1), max_overflow=1)
    try:
        return await run(database, source, args)
    finally:
        await database.engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("worker", "observe", "soak", "status", "rehearse", "upgrade", "rollback"))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--lanes", type=int, choices=range(1, 9), default=1,
                        help="Concurrent PgQueuer consumers in a persistent worker (default 1)")
    parser.add_argument("--public-quotes", action="store_true")
    parser.add_argument("--metrics-port", type=int)
    parser.add_argument("--confirm-rollback", action="store_true")
    parser.add_argument("--target", choices=migrate.ROLLBACK_TARGETS, help="Explicit rollback schema revision")
    parser.add_argument("--duration-seconds", type=int, help="Soak duration, default 86400")
    parser.add_argument("--interval-seconds", type=int, help="Soak interval, default 5")
    parser.add_argument("--report", type=Path, help="New file for the aggregate soak observation")
    args = parser.parse_args(argv)
    if args.lanes > 1 and (args.operation != "worker" or args.once):
        parser.error("Use --lanes only with a persistent worker")
    if (args.operation in ("rollback", "rehearse")) != bool(args.target):
        parser.error("--target is required only for rollback and rehearse")
    if args.confirm_rollback and args.operation != "rollback":
        parser.error("--confirm-rollback is only valid for rollback")
    if args.operation == "soak":
        from .acceptance import valid_identity
        from .site_review import MIN_DURATION

        args.target = os.getenv("FD_EXCHANGE_TARGET", "")
        args.release = os.getenv("FD_EXCHANGE_RELEASE", "")
        if not valid_identity(args.target, args.release):
            parser.error("Set FD_EXCHANGE_TARGET and FD_EXCHANGE_RELEASE for this deployment")
        if not args.report or args.report.exists() or args.once or args.confirm_rollback:
            parser.error("Use soak with --report pointing to a new file, without --once or --confirm-rollback")
        if args.duration_seconds is None:
            args.duration_seconds = MIN_DURATION
        if args.interval_seconds is None:
            args.interval_seconds = min(5, args.duration_seconds)
        if not 1 <= args.duration_seconds <= 30 * 86400 or not 1 <= args.interval_seconds <= min(60, args.duration_seconds):
            parser.error("Use 1–2592000 seconds and an interval of 1–60 seconds within that duration")
    elif any(arg is not None for arg in (args.report, args.duration_seconds, args.interval_seconds)):
        parser.error("Report and interval options require soak")
    if args.metrics_port is not None and (args.operation != "observe" or args.once or not 1 <= args.metrics_port <= 65535):
        parser.error("Use a dedicated loopback metrics port with a persistent observer")
    if args.operation == "rollback" and not args.confirm_rollback:
        parser.error("Rehearse and stop the venue before using --confirm-rollback")
    url = os.environ.get("PAPER_DATABASE_URL", "")
    try:
        if not is_local_paper_database(url):
            raise ValueError
    except Exception:
        parser.error("Use the isolated loopback venue database")
    source = "public" if args.public_quotes else "local_synthetic"
    try:
        if __name__ == "__main__" and args.operation == "worker" and not args.once:
            return venue_loop.run_accounting_worker(_serve(url, source, args))
        return venue_loop.run(_serve(url, source, args))
    except KeyboardInterrupt:
        return 130
    except Exception:
        raise SystemExit("Service check failed. Verify venue, revision, outstanding work and service locks.") from None


if __name__ == "__main__":
    raise SystemExit(main())
