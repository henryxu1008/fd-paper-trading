"""Run the venue-only Alembic chain on an already bootstrapped loopback exchange."""
import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from ..persistence.base import is_local_paper_database
from .deployment import trial_enabled
from .work_store import LEADER, MIGRATE, WORKERS
from .ops_identity import VENUE_IDENTITY, read_venue, verify_venue
from .venue_revisions import BASE, HEAD, REVISIONS, ROLLBACK_TARGETS

# Alembic installs module proxies while a command is running. Avoid
# overlapping commands on independent venues in the same event loop.
_commands = asyncio.Lock()


# Shared with the leader's admission query. A marker alone is insufficient
# after an interrupted or incomplete operator restore.
HEALTHY_SCHEMA = """
    EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_venue')
            AND attname='workspace_id' AND atttypid='uuid'::regtype AND attnotnull AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_venue')
                AND attname='trial_mode' AND atttypid='boolean'::regtype AND attnotnull AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_venue')
                AND attname='trial_live_quotes' AND atttypid='boolean'::regtype AND attnotnull AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('exchange_venue')
                AND conname='ck_trial_live_quotes' AND convalidated)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_trial_challenges')
                AND attname='batch' AND atttypid='varchar'::regtype AND atttypmod=44 AND attnotnull AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_trial_challenges')
                AND attname='retired_at' AND atttypid='int8'::regtype AND NOT attnotnull AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_trial_challenges')
                AND attname='email' AND NOT attnotnull AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_trial_challenges')
                AND attname='delivery' AND atttypid='varchar'::regtype AND attnotnull AND NOT attisdropped)
    AND 2 = (SELECT count(*) FROM pg_attribute WHERE attrelid IN
             (to_regclass('exchange_trial_challenges'), to_regclass('exchange_wallets'))
             AND attname='initial_usdt' AND atttypid='int4'::regtype AND attnotnull AND NOT attisdropped)
    AND 5 = (SELECT count(*) FROM pg_constraint WHERE convalidated AND
             ((conrelid=to_regclass('exchange_trial_challenges')
               AND conname IN ('ck_trial_delivery','ck_trial_initial_usdt','ck_trial_public','ck_exchange_trial_purpose'))
              OR (conrelid=to_regclass('exchange_wallets') AND conname='ck_wallet_initial_usdt')))
    AND 10 = (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('exchange_trial_challenges')
              AND attname IN ('id','email','purpose','digest','created_at','expires_at','consumed_at',
                              'revoked_at','user_id','issued_by') AND NOT attisdropped)
    AND 2 = (SELECT count(*) FROM pg_index WHERE indrelid=to_regclass('exchange_trial_challenges')
             AND indexrelid IN (to_regclass('uq_exchange_trial_recipient'), to_regclass('uq_exchange_trial_digest'))
             AND indisunique AND indisvalid)
    AND EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('exchange_fill_channels')
                AND conname='ck_fill_channel_scope' AND convalidated)
    AND 2 = (SELECT count(*) FROM pg_index WHERE indrelid=to_regclass('exchange_fill_channels')
             AND indexrelid IN (to_regclass('uq_fill_channel_request'), to_regclass('uq_fill_channel_owner'))
             AND indisvalid AND indisunique)
    AND to_regclass('exchange_inbox_state') IS NOT NULL
    AND 3 = (SELECT count(*) FROM pg_constraint WHERE conrelid=to_regclass('exchange_identity_reviews')
              AND conname IN ('ck_identity_review_status','ck_identity_review_decision','ck_identity_material_pair') AND convalidated)
    AND to_regclass('exchange_nile_addresses') IS NOT NULL
    AND EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('exchange_nile_claims')
                AND conname='ck_nile_claim_state' AND convalidated)
    AND EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('exchange_nile_credits')
                AND conname='ck_nile_credit_value' AND convalidated)
    AND EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('exchange_nile_withdrawals')
                AND conname='ck_nile_withdrawal_state' AND convalidated)
    AND EXISTS (SELECT FROM pg_index WHERE indrelid=to_regclass('exchange_nile_payout_proofs')
                AND indisprimary AND indisvalid)
    AND EXISTS (SELECT FROM pg_constraint WHERE conrelid=to_regclass('exchange_timed_option_terms')
                AND conname='ck_timed_option_terms' AND convalidated)
    AND 2 = (SELECT count(*) FROM pg_constraint WHERE convalidated AND
             ((conrelid=to_regclass('exchange_real_usdt_accounts') AND conname='ck_real_usdt_balance')
               OR (conrelid=to_regclass('exchange_real_usdt_requests') AND conname='ck_real_usdt_request')))
    AND to_regclass('exchange_real_usdt_entries') IS NOT NULL
    AND to_regclass('exchange_real_usdt_proofs') IS NOT NULL
    AND to_regclass('exchange_work.writer') IS NOT NULL
    AND to_regclass('exchange_work.worker_instances') IS NOT NULL
    AND to_regclass('exchange_work.worker_health') IS NOT NULL
    AND EXISTS (SELECT FROM pg_trigger WHERE tgrelid=to_regclass('exchange_work.pulse')
                AND tgname='capture_worker' AND tgenabled IN ('O', 'A'))
    AND to_regclass('exchange_closed_commands') IS NOT NULL
    AND to_regclass('ix_exchange_trader_archive') IS NOT NULL
    AND 8 = (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('exchange_social_appeals')
             AND attname IN ('id','item_id','hide_id','policy','status','reason','appealed_at','review_id')
             AND NOT attisdropped)
    AND to_regclass('ix_exchange_social_active_hide') IS NOT NULL
    AND to_regclass('ix_exchange_social_appeals_queue') IS NOT NULL
    AND to_regclass('exchange_work.ix_fd_log_expiry') IS NOT NULL
    AND 3 = (SELECT count(*) FROM pg_trigger WHERE tgrelid=to_regclass('exchange_messages')
             AND tgname IN ('exchange_inbox_insert','exchange_inbox_delete','exchange_inbox_update')
             AND tgenabled IN ('O', 'A'))
    AND to_regclass('ix_exchange_copy_receipts') IS NOT NULL
    AND to_regclass('exchange_work.fd_pgqueuer') IS NOT NULL
    AND to_regclass('exchange_work.fd_pgqueuer_log') IS NOT NULL
    AND to_regclass('exchange_work.pulse') IS NOT NULL
    AND to_regclass('exchange_work.recovery') IS NOT NULL
    AND to_regclass('exchange_work.health') IS NOT NULL
    AND to_regclass('exchange_work.service_health') IS NOT NULL
    AND to_regclass('exchange_work.wallet_schedule') IS NOT NULL
    AND to_regclass('exchange_work.audit_totals') IS NOT NULL
    AND to_regclass('exchange_work.recovery_gaps') IS NOT NULL
    AND to_regclass('ix_orders_replaces_order_id') IS NOT NULL
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('orders')
                AND attname='replaces_order_id' AND NOT attisdropped)
    AND to_regclass('exchange_portfolio_policies') IS NOT NULL
    AND to_regclass('exchange_strategy_versions') IS NOT NULL
    AND to_regclass('exchange_strategy_decisions') IS NOT NULL
    AND to_regclass('exchange_strategy_actions') IS NOT NULL
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_copy_plans')
                AND attname='diagnostics' AND atttypid='jsonb'::regtype AND NOT attisdropped)
    AND EXISTS (SELECT FROM pg_attribute WHERE attrelid=to_regclass('exchange_venue_audit')
                AND attname='diagnosis' AND atttypid='jsonb'::regtype AND NOT attisdropped)
    AND 2 = (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('exchange_candles')
             AND attname IN ('revision', 'recorded_at') AND atttypid='bigint'::regtype AND NOT attisdropped)
    AND to_regclass('ix_exchange_candles_revision') IS NOT NULL
    AND 4 = (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('exchange_mobile_quick')
             AND attname IN ('user_id', 'revision', 'symbols', 'amounts') AND NOT attisdropped)
    AND 5 = (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('exchange_notification_preferences')
             AND attname IN ('user_id', 'revision', 'categories', 'quiet_start', 'quiet_end') AND NOT attisdropped)
    AND 2 = (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('exchange_venue_plans')
             AND attname IN ('source_release', 'grant_id') AND NOT attisdropped)
"""


async def serialize(connection):
    if not is_local_paper_database(str(connection.engine.url)):
        raise ValueError("An isolated loopback venue is required")
    await connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATE})


async def check_bootstrap(connection, source):
    """Called under the migration lock before creating any shared or venue tables."""
    if trial_enabled():
        if source != "local_synthetic":
            raise RuntimeError("Trial requires a synthetic venue")
        if await connection.scalar(text("""
            SELECT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace
                           AND relkind IN ('r', 'p', 'v', 'm', 'f'))
        """)):
            raise RuntimeError("Trial requires a new empty database")


async def guard_classic(connection):
    """Classic paper shares users with a venue. It cannot serve a trial database."""
    await serialize(connection)
    if trial_enabled():
        raise RuntimeError("Trial requires a synthetic venue")
    if await connection.scalar(text("SELECT to_regclass('public.exchange_venue') IS NOT NULL")):
        row = await connection.scalar(text(VENUE_IDENTITY))
        if not row or row.get("trial_mode", False) is not False:
            raise RuntimeError("Practice trial mode mismatch")


async def current(connection):
    if not await connection.scalar(text("SELECT to_regclass('public.exchange_schema_version') IS NOT NULL")):
        return None
    revisions = (await connection.scalars(text("SELECT version_num FROM exchange_schema_version"))).all()
    if len(revisions) != 1 or revisions[0] not in REVISIONS:
        raise RuntimeError("Unsupported venue schema version")
    return revisions[0]


def _run(bind, target, down):
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")).replace("%", "%%"))
    config.attributes["connection"] = bind
    # A later revision can refuse an operation after earlier steps ran.
    # Roll back the entire chain even when the caller catches that error.
    with bind.begin_nested():
        (command.downgrade if down else command.upgrade)(config, target)


async def migrate(connection, source, target=HEAD):
    """Caller owns the outer transaction, including all DDL and the version marker."""
    if target not in REVISIONS or source not in ("local_synthetic", "public"):
        raise ValueError("Invalid venue or revision")
    await serialize(connection)
    row = await connection.scalar(text(VENUE_IDENTITY))
    if not row or row.get("source") != source:
        raise ValueError("Venue source mismatch")
    before = await current(connection)
    # Check the selected database before any revision changes, including
    # direct downgrades and upgrades of older schemas retaining the identity.
    verify_venue(row, source, legacy=before != HEAD)
    if target != HEAD and row.get("trial_mode"):
        raise RuntimeError("Trial databases cannot roll back to open registration")
    if before == target:
        if target == HEAD and not await connection.scalar(text(f"SELECT {HEALTHY_SCHEMA}")):
            raise RuntimeError("Missing venue infrastructure")
        return before
    if before is None and target != HEAD:
        raise ValueError("Cannot downgrade an unversioned venue")
    for key in (LEADER, WORKERS):
        if not await connection.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}):
            raise RuntimeError("Stop the active venue and accounting workers before migrating")
    down = before is not None and REVISIONS.index(before) > REVISIONS.index(target)
    async with _commands:
        await connection.run_sync(_run, target, down)
    if await current(connection) != target:
        raise RuntimeError("Venue migration did not reach the requested revision")
    if target == HEAD:
        await read_venue(connection, source)
        if not await connection.scalar(text(f"SELECT {HEALTHY_SCHEMA}")):
            raise RuntimeError("Missing venue infrastructure")
    return target


async def rollback_plan(connection, source, target):
    """The operator and the pinned CI probes admit exactly the same rollback targets."""
    if target not in ROLLBACK_TARGETS:
        raise ValueError("Unsupported rollback target")
    await serialize(connection)
    if await current(connection) != HEAD:
        raise RuntimeError("Start the rollback on the latest venue revision")
    await migrate(connection, source)
    if trial_enabled():
        raise RuntimeError("Trial databases cannot roll back to open registration")
    depth = await connection.scalar(text("SELECT count(*) FROM exchange_work.fd_pgqueuer"))
    return dict(current=HEAD, target=target, queue_depth=depth,
                queue="drain_then_remove" if target == BASE else "preserve",
                permissions="pause_affected_plans_revoke_affected_permits" if target == BASE else "preserve",
                preferences="active" if REVISIONS.index(target) >= REVISIONS.index("venue_64_notifications")
                else "preserved_inactive",
                mobile_quick="active" if REVISIONS.index(target) >= REVISIONS.index("venue_84_mobile")
                else "preserved_inactive",
                pending_recovery=await connection.scalar(text("SELECT count(*) FROM exchange_work.recovery")),
                missing_orders=await connection.scalar(text(
                    "SELECT coalesce(sum(missing_orders),0)::bigint FROM exchange_work.recovery")))


async def rollback(connection, source, target):
    plan = await rollback_plan(connection, source, target)
    revision = await migrate(connection, source, plan["target"])
    installed = await connection.scalar(text("SELECT to_regclass('exchange_work.fd_pgqueuer') IS NOT NULL"))
    if installed != (target != BASE):
        raise RuntimeError("Unexpected task table after rollback")
    if installed:
        from .work_store import queries
        await (await queries(connection)).verify_schema()
    return revision


async def rehearse(connection, source, target=BASE):
    """Run the operator rollback and re-upgrade in a savepoint, then undo both."""
    await serialize(connection)
    rehearsal = await connection.begin_nested()
    try:
        await rollback(connection, source, target)
        await migrate(connection, source)
        from .work_store import queries
        await (await queries(connection)).verify_schema()
    finally:
        await rehearsal.rollback()
    return await current(connection)
