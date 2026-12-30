"""One-way quote admission for the simulated customer venue."""
import asyncpg

from .order_receipts import TERMINAL

# Keep the read-only report usable on the previous schema before upgrading.
# These are fixed schema literals. No user, catalogue or symbol filter: even
# disabled accounts and symbols no longer listed can still carry exposure.
_NOT_FINAL = "status NOT IN (" + ", ".join(f"'{state}'" for state in TERMINAL) + ")"
_CHECKS = (
    ("pending_orders", "exchange_trades", "status = 'PENDING'"),
    ("positions", "exchange_trades", "status = 'ACTIVE'"),
    ("unresolved_trades", "exchange_trades",
     "status NOT IN ('PENDING','ACTIVE','FILLED','CANCELLED','CLOSED','LIQUIDATED','EXPIRED')"),
    ("holdings", "exchange_holdings", "quantity <> 0 OR locked <> 0 OR cost_basis <> 0"),
    ("copy_plans", "exchange_copy_plans", "status <> 'STOPPED' OR cash <> 0 OR quantity <> 0"),
    ("price_alerts", "exchange_alerts", "true"),
    ("venue_orders", "exchange_venue_orders", _NOT_FINAL),
    ("sandbox_orders", "exchange_sandbox_orders", _NOT_FINAL),
    ("venue_plans", "exchange_venue_plans", "status <> 'exited'"),
    ("venue_permits", "exchange_venue_controls", "permit IS NOT NULL"),
    ("demo_runs", "exchange_demo_rehearsals", "started_at IS NOT NULL AND finished_at IS NULL"),
    ("recovery", "exchange_work.recovery", "cardinality(pending) > 0 OR missing_orders <> 0"),
)
PREFLIGHT_SQL = "SELECT " + ",\n       ".join(
    f"(SELECT count(*) FROM {table} WHERE {condition}) AS {name}" for name, table, condition in _CHECKS
)
_TABLES = ", ".join(dict.fromkeys(table for _, table, _ in _CHECKS))


async def trial_quote_blockers(conn: asyncpg.Connection) -> dict[str, int]:
    """Read one consistent snapshot without returning account or order identifiers."""
    return dict(await conn.fetchrow(PREFLIGHT_SQL))


async def ensure_trial_quotes(conn: asyncpg.Connection, enabled: bool) -> None:
    """Run in the elected writer's transaction, after fencing the old lease."""
    from .work_store import LEADER

    if not conn.is_in_transaction() or type(enabled) is not bool:
        raise RuntimeError("Trial quote admission requires a transaction and an explicit mode")
    # Reentrant for the leader connection. A different process may never
    # change the price basis while a writer is serving the old one.
    if not await conn.fetchval("SELECT pg_try_advisory_xact_lock($1)", LEADER):
        raise RuntimeError("Trial quote admission requires exclusive leadership")
    current = await conn.fetchval("""
        SELECT trial_live_quotes FROM exchange_venue
        WHERE id=1 AND trial_mode AND source='local_synthetic' FOR UPDATE
    """)
    if current is None:
        raise RuntimeError("Trial quotes require an isolated simulated trial venue")
    if current == enabled:
        return  # Existing positions are normal after a successful cutover.
    if current:
        raise RuntimeError("Trial live quotes cannot revert to synthetic prices")

    # Only the first cutover needs a write barrier. Count from a fresh
    # snapshot *after* outstanding writes commit, then hold the barrier
    # until the new lease commits. A repeatable snapshot could miss them.
    if await conn.fetchval("SHOW transaction_isolation") != "read committed":
        raise RuntimeError("Trial quote cutover requires READ COMMITTED isolation")
    await conn.execute(f"LOCK TABLE {_TABLES} IN SHARE MODE")
    counts = await trial_quote_blockers(conn)
    if any(counts.values()):
        blocked = ", ".join(f"{key}={count}" for key, count in counts.items() if count)
        raise RuntimeError(f"Trial quote cutover blocked by outstanding exposure ({blocked})")
    await conn.execute("UPDATE exchange_venue SET trial_live_quotes=true WHERE id=1")
