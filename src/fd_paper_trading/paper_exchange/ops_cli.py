"""Dedicated local worker, independent observer and offline migration entrypoints."""
import argparse
import asyncio
import json
import os
import time
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import text

from ..persistence.base import create_database, is_local_paper_database
from . import migrate
from .work_store import WORKERS


async def _source(conn, source):
    if await conn.scalar(text("SELECT source FROM exchange_venue WHERE id=1")) != source:
        raise RuntimeError("Venue source mismatch")


async def worker(database, source, *, once=False):
    from .accounting import Accounting
    from .telemetry import Telemetry
    from .work_queue import drain

    # No web application, security keys, trading client or scheduling loop.
    state = SimpleNamespace(db=database, exchange_clock=lambda: int(time.time()), accounting_worker=True,
                            exchange_tape=SimpleNamespace(name=source), telemetry=Telemetry())
    state.exchange_accounting = Accounting(SimpleNamespace(state=state))
    ident = uuid4()
    try:
        async with database.engine.connect() as guard:
            # Hold a shared lock for the process lifetime, including while
            # idle. A migration lock is exclusive. Avoid idle transactions.
            await guard.execution_options(isolation_level="AUTOCOMMIT")
            await guard.execute(text("SELECT pg_advisory_lock_shared(:key)"), {"key": WORKERS})
            try:
                await _source(guard, source)
                if await migrate.current(guard) != migrate.HEAD:
                    raise RuntimeError("Unsupported venue schema")
                while True:
                    await guard.execute(text("SELECT 1"))
                    count, failures = await drain(state, ident)
                    if once:
                        print(json.dumps(dict(processed=count, failed=failures)))
                        return 2 if failures else 0
                    if not count:
                        await asyncio.sleep(2)
            finally:
                # Never return a session-level advisory lock to the SQLAlchemy pool.
                await guard.invalidate()
    finally:
        state.telemetry.provider.shutdown()


async def run(database, source, args):
    if args.operation == "worker":
        return await worker(database, source, once=args.once)
    if args.operation == "observe":
        from .observer import watch

        return await watch(database, source, once=args.once, port=args.metrics_port)
    async with database.engine.begin() as connection:
        await _source(connection, source)
        if args.operation == "rehearse":
            revision = await migrate.rehearse(connection, source)
        elif args.operation == "status":
            revision = await migrate.current(connection)
        else:
            revision = await migrate.migrate(connection, source,
                                             migrate.BASE if args.operation == "rollback" else migrate.HEAD)
    print(json.dumps(dict(operation=args.operation, revision=revision)))
    return 0


async def _serve(url, source, args):
    database = create_database(url, pool_size=3, max_overflow=1)
    try:
        return await run(database, source, args)
    finally:
        await database.engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("worker", "observe", "status", "rehearse", "upgrade", "rollback"))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--public-quotes", action="store_true")
    parser.add_argument("--metrics-port", type=int)
    parser.add_argument("--confirm-rollback", action="store_true")
    args = parser.parse_args(argv)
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
        return asyncio.run(_serve(url, source, args))
    except KeyboardInterrupt:
        return 130
    except Exception:
        raise SystemExit("Service check failed. Verify venue, revision, outstanding work and service locks.") from None


if __name__ == "__main__":
    raise SystemExit(main())
