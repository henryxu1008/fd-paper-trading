"""Account-scoped restore barriers survive process restarts and cannot be downgraded away."""
import sqlalchemy as sa
from alembic import op

from fd_paper_trading.paper_exchange.restore_seal import RECOVERY_TABLE
from fd_paper_trading.paper_exchange.supervision import _LOCK

revision = "venue_55"
down_revision = "venue_54"


def upgrade():
    op.execute(RECOVERY_TABLE)
    # Only the owner may publish leadership. Non-owner workers get write
    # access to the single worker row and no direct access to restore holds.
    op.execute("ALTER TABLE exchange_work.pulse ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY worker_pulse ON exchange_work.pulse USING (service='worker') "
               "WITH CHECK (service='worker')")
    op.execute(f"""CREATE VIEW exchange_work.health AS
        SELECT EXISTS (SELECT FROM pg_locks WHERE {_LOCK}) AS elected,
            a.external, a.healthy AS api_ok, w.healthy AS worker_ok, w.external AS separate,
            extract(epoch FROM statement_timestamp()-a.seen)::bigint AS api_age,
            extract(epoch FROM statement_timestamp()-w.seen)::bigint AS worker_age,
            w.processed, w.failed, q.depth, q.age,
            EXISTS (SELECT FROM exchange_work.recovery) AS recovery,
            EXISTS (SELECT FROM exchange_reconciliations WHERE report->>'ok'='false')
            OR EXISTS (SELECT FROM exchange_venue_days WHERE blocked) AS difference
        FROM (SELECT count(*) AS depth, coalesce(extract(epoch FROM statement_timestamp()-min(created))::bigint,0) AS age
              FROM exchange_work.fd_pgqueuer) q
        LEFT JOIN exchange_work.pulse a ON a.service='api'
        LEFT JOIN exchange_work.pulse w ON w.service='worker'
    """)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM exchange_work.recovery)")):
        raise RuntimeError("Cannot remove pending recovery checks")
    op.execute("DROP VIEW exchange_work.health")
    op.execute("DROP POLICY worker_pulse ON exchange_work.pulse")
    op.execute("ALTER TABLE exchange_work.pulse DISABLE ROW LEVEL SECURITY")
    op.drop_table("recovery", schema="exchange_work")
