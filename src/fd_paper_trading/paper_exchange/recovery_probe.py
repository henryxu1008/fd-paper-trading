"""Collect a frozen loopback venue, or compare saved aggregates without a database."""
import argparse
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path
from uuid import UUID

from sqlalchemy import String, case, func, null, select, text

from ..persistence import base
from . import acceptance, migrate
from .accounting import inspect_wallet
from .command_receipts import ClosedCommand
from .discipline import Discipline
from .models import Balance, CopyPlan, Entry, Holding, Publication, Trade, Wallet
from .ops_identity import read_venue
from .order_receipts import TERMINAL
from .quant_models import Decision, PortfolioPolicy, Version, VersionAction
from .recovery_proof import SUPPORTED, Inventory, Observation, Snapshot
from .venue_models import Control, Plan, VenueDay, VenueOrder, VenuePosting
from .work_store import LEADER, MIGRATE, WORKERS


def _sealed(column):
    """Project only the intentional control changes in database_backup.activate."""
    if column.table is Control.__table__ and column.name in ("permit", "keys_version", "keys_checked_at"):
        return null()
    if column.table is Plan.__table__ and column.name == "status":
        return case((column == "active", "paused"), else_=column)
    return column


async def _digest(session, *models, sealed=False):
    """Hash rows in key order with PostgreSQL's exact numeric and JSONB rendering."""
    digest = hashlib.sha256()
    count = 0
    for model in models:
        table = model.__table__
        digest.update((table.name + "\n").encode())
        # A previous installation may predate command withdrawals altogether.
        # Hash its empty table marker just as on a fresh upgrade.
        if model is ClosedCommand and not await session.scalar(text(
            "SELECT to_regclass('public.exchange_closed_commands') IS NOT NULL"
        )):
            continue
        # Any non-zero lease is separately counted as an unresolved order.
        columns = [_sealed(c) if sealed else c for c in table.c if not (model is VenueOrder and c.name == "busy_until")]
        keys = [c.collate("C") if isinstance(c.type, String) else c for c in table.primary_key]
        query = select(func.jsonb_build_array(*columns).cast(String)).order_by(*keys)
        rows = await session.stream_scalars(query.execution_options(yield_per=512))
        try:
            async for row in rows:
                digest.update(row.encode())
                digest.update(b"\n")
                count += 1
        finally:
            await rows.close()
    return count, digest.hexdigest()


async def _inventory(session):
    failures = wallets = 0
    owners = await session.stream_scalars(select(Wallet).order_by(Wallet.user_id).execution_options(yield_per=128))
    try:
        async for wallet in owners:
            report = await inspect_wallet(session, wallet)
            failures += int(not report["ok"])
            wallets += 1
    finally:
        await owners.close()
    entries, ledger = await _digest(session, Entry, VenuePosting)
    orders, tickets = await _digest(session, Trade, VenueOrder)
    _, funds = await _digest(session, Wallet, Holding, Balance, CopyPlan)
    _, strategies = await _digest(session, Publication, Version, Decision, VersionAction)
    _, days = await _digest(session, VenueDay)
    blocked = await session.scalar(select(func.count()).select_from(VenueDay).where(VenueDay.blocked))
    controls = (Discipline, PortfolioPolicy, Control, Plan, ClosedCommand)
    _, raw = await _digest(session, *controls)
    _, sealed = await _digest(session, *controls, sealed=True)
    return Inventory(wallets=wallets, entries=entries, orders=orders, ledger_digest=ledger,
                     funds_digest=funds, orders_digest=tickets, strategies_digest=strategies,
                     days_digest=days, blocked_days=blocked, controls_digest=raw, sealed_controls_digest=sealed), failures


def _ms():
    return time.time_ns() // 1_000_000


def _host_pin(mode, workspace):
    # Recreating an app container may change its hostname on the same machine.
    # Target pins come from the operator's persistent host inventory, never the container.
    host = "rehearsal"
    if mode == "target":
        registered = UUID(os.getenv("FD_EXCHANGE_HOST_ID", ""))
        if not registered.int or str(registered) == workspace:
            raise ValueError("Expected an independent host identity")
        host = str(registered)
    return hashlib.sha256(f"{workspace}/host/{host}".encode()).hexdigest()


async def _inspect(database, source, mode):
    """Block other participating writers during the full read-only reconciliation."""
    started = _ms()
    identity = acceptance.identity()
    if not identity:
        raise ValueError("Pin workspace, release and deployment")
    host = _host_pin(mode, identity["workspace_id"])
    async with database.session_factory.begin() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        for key in (MIGRATE, LEADER, WORKERS):
            if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}):
                raise RuntimeError("Stop the exchange, migrator and workers")
        revision = await migrate.current(session)
        workspace = str(await read_venue(session, source, legacy=revision != migrate.HEAD))
        if workspace != identity["workspace_id"]:
            raise RuntimeError("Workspace pin changed")
        if revision == migrate.HEAD:
            if not await session.scalar(text(f"SELECT {migrate.HEALTHY_SCHEMA}")):
                raise RuntimeError("Incomplete schema")
        elif revision not in SUPPORTED:
            raise RuntimeError("Unsupported schema")
        system = await session.scalar(text("SELECT system_identifier::text FROM pg_control_system()"))
        if not system:
            raise RuntimeError("Missing cluster identity")
        inventory, failures = await _inventory(session)
        # Count open or uncertain orders once, even if the seal queued them.
        # Also include absent references and count-only legacy gaps.
        unresolved = await session.scalar(text("""
            WITH pending AS (
                SELECT owner, binding, unnest(pending) FROM exchange_work.recovery
                UNION
                SELECT owner, binding, request_id FROM exchange_venue_orders
                WHERE status <> ALL(CAST(:terminal AS varchar[])) OR busy_until <> 0
                   OR routing->>'pending' IS NOT NULL
            )
            SELECT (SELECT count(*) FROM pending) +
                   coalesce(sum(greatest(abs(r.missing_orders), (
                       SELECT count(*) FROM exchange_work.recovery_gaps g
                       WHERE (g.owner,g.binding,g.recovery_id)=(r.owner,r.binding,r.recovery_id)
                   ))),0)::bigint FROM exchange_work.recovery r
        """), {"terminal": list(TERMINAL)})
    return Snapshot(version="7.5", mode=mode, source=source, **identity,
                    revision=revision, inventory=inventory, failures=failures, unresolved=unresolved,
                    host=host,
                    cluster=hashlib.sha256(f"{workspace}/cluster/{system}".encode()).hexdigest(),
                    started_ms=started, finished_ms=_ms())


async def snapshot(source="local_synthetic", mode="rehearsal"):
    url = os.environ["PAPER_DATABASE_URL"]
    if not base.is_local_paper_database(url):
        raise ValueError("Expected an isolated loopback venue")
    database = base.create_database(url, pool_size=1, max_overflow=0)
    try:
        return await _inspect(database, source, mode)
    finally:
        await database.engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="operation", required=True)
    capture = actions.add_parser("snapshot", help="Read a stopped deployment with the workspace pin set")
    capture.add_argument("--target-drill", action="store_true", help="Mark as operator-managed target observation")
    capture.add_argument("--public-quotes", action="store_true", help="Read the local public-quote database")
    recover = actions.add_parser("restore", help="Compare source and restored snapshots")
    recover.add_argument("snapshots", type=Path, nargs=2)
    recover.add_argument("--backup-ms", type=int, required=True, help="Backup start, UTC epoch milliseconds")
    recover.add_argument("--failure-ms", type=int, required=True, help="Simulated failure, UTC epoch milliseconds")
    cycle = actions.add_parser("rollback", help="Compare previous, upgraded, rolled back and upgraded again")
    cycle.add_argument("snapshots", type=Path, nargs=4)
    for sub in (capture, recover, cycle):
        sub.add_argument("--report", required=True, type=Path, help="New file in a private operator directory")
    args = parser.parse_args(argv)
    try:
        if args.operation == "snapshot":
            result = asyncio.run(snapshot("public" if args.public_quotes else "local_synthetic",
                                          "target" if args.target_drill else "rehearsal"))
            ok = not (result.failures or result.unresolved or result.inventory.blocked_days)
            stats = dict(mode=result.mode, finished_ms=result.finished_ms, failures=result.failures,
                         unresolved=result.unresolved, blocked_days=result.inventory.blocked_days)
        else:
            rows = [Snapshot.model_validate(acceptance.read(path.resolve())) for path in args.snapshots]
            result = Observation(operation=args.operation, snapshots=rows, backup_ms=getattr(args, "backup_ms", None),
                                 failure_ms=getattr(args, "failure_ms", None))
            ok, metrics, at = result.compare()
            stats = dict(mode=rows[-1].mode, at=at, measurements=metrics)
        with open(args.report, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
            out.write(result.model_dump_json(indent=2))
    except Exception as exc:
        # Database exceptions may include statements, row data or a connection URL.
        print(json.dumps(dict(operation=args.operation, error=type(exc).__name__)))
        return 2
    print(json.dumps(dict(operation=args.operation, consistent=ok, **stats)))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
