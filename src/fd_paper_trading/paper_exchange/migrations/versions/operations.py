"""Observe outstanding wallet work and commit counters with queue receipts."""
import sqlalchemy as sa
from alembic import op

from fd_paper_trading.paper_exchange.restore_seal import GAP_TABLE
from fd_paper_trading.paper_exchange.supervision import _LOCK

revision = "venue_651_operations"
down_revision = "venue_64_notifications"


def upgrade():
    op.execute(GAP_TABLE)
    op.execute("""
        CREATE TABLE exchange_work.audit_totals (
            worker uuid PRIMARY KEY, processed bigint NOT NULL, failed bigint NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        ALTER TABLE exchange_work.pulse
            ADD COLUMN deployment varchar(48), ADD COLUMN build varchar(40), ADD COLUMN scheduler_pid int
    """)
    # The earliest unverified booking is due immediately. A verified wallet
    # is due after a minute or at the next UTC boundary, whichever comes first.
    op.execute("""
        CREATE VIEW exchange_work.wallet_schedule AS
        SELECT w.user_id, r.checked_at,
            CASE WHEN r.sequence IS DISTINCT FROM w.sequence OR r.user_id IS NULL THEN
                coalesce(CASE WHEN e.detail->>'booked_at' ~ '^[0-9]{1,12}$'
                              THEN (e.detail->>'booked_at')::bigint END,
                         e.occurred_at, r.checked_at, w.reset_at, 0)
            ELSE least(r.checked_at + 60, (r.checked_at / 86400 + 1) * 86400) END AS due_at,
            r.sequence IS DISTINCT FROM w.sequence OR r.user_id IS NULL AS changed,
            EXISTS (SELECT FROM exchange_work.fd_pgqueuer q WHERE q.dedupe_key=w.user_id::text) AS queued
        FROM exchange_wallets w LEFT JOIN exchange_reconciliations r ON w.user_id=r.user_id
        LEFT JOIN exchange_entries e ON e.user_id=w.user_id AND e.sequence=coalesce(r.sequence,0)+1
    """)
    # Keep the previous health view intact so a rollback preserves its grants.
    # Do not expose wallet identifiers or the scheduler lease to observers.
    op.execute(f"""
        CREATE VIEW exchange_work.service_health AS
        SELECT h.*, totals.attempts, totals.errors, waiting.due, waiting.unqueued, waiting.overdue,
               a.deployment, a.build, a.scheduler_pid
        FROM exchange_work.health h
        CROSS JOIN (SELECT coalesce(sum(processed),0)::bigint AS attempts,
                           coalesce(sum(failed),0)::bigint AS errors FROM exchange_work.audit_totals) totals
        CROSS JOIN (
            SELECT count(*) AS due, count(*) FILTER (WHERE NOT queued) AS unqueued,
                coalesce(max(greatest(0, epoch - due_at)),0)::bigint AS overdue
            FROM exchange_work.wallet_schedule
            CROSS JOIN (SELECT floor(extract(epoch FROM statement_timestamp()))::bigint AS epoch) clock
            WHERE changed OR due_at <= epoch OR checked_at > epoch
        ) waiting
        LEFT JOIN exchange_work.pulse a ON a.service='api'
           AND EXISTS (SELECT FROM pg_locks WHERE {_LOCK} AND pid=a.scheduler_pid)
    """)
    # Upgrade pre-provisioned local services with the same grants as a new
    # installation. Never create roles or confer access on unrelated logins.
    op.execute("""
        DO $roles$
        BEGIN
          IF EXISTS (SELECT FROM information_schema.table_privileges WHERE table_schema='exchange_work'
              AND table_name='health' AND grantee='venue_observer' AND privilege_type='SELECT') THEN
            GRANT SELECT ON exchange_work.service_health TO venue_observer;
          END IF;
          IF EXISTS (SELECT FROM information_schema.table_privileges WHERE table_schema='exchange_work'
              AND table_name='pulse' AND grantee='venue_worker' AND privilege_type='UPDATE') THEN
            GRANT SELECT, INSERT, UPDATE ON exchange_work.audit_totals TO venue_worker;
          END IF;
        END $roles$
    """)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM exchange_work.recovery WHERE missing_orders>0)")):
        raise RuntimeError("Cannot downgrade pending recovery gaps")
    op.execute("DROP VIEW exchange_work.service_health")
    op.execute("DROP VIEW exchange_work.wallet_schedule")
    op.execute("""
        INSERT INTO exchange_work.pulse AS p (service, lease, seen, healthy, external, processed, failed)
        SELECT 'worker', gen_random_uuid(), to_timestamp(0), false, false, sum(processed), sum(failed)
        FROM exchange_work.audit_totals HAVING count(*) > 0
        ON CONFLICT (service) DO UPDATE SET processed=p.processed+EXCLUDED.processed, failed=p.failed+EXCLUDED.failed
    """)
    op.execute("DROP TABLE exchange_work.audit_totals")
    op.execute("ALTER TABLE exchange_work.pulse DROP COLUMN deployment, DROP COLUMN build, DROP COLUMN scheduler_pid")
    # Past gap evidence is append-only. Earlier programs safely ignore this table.
