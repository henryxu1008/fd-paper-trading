"""Store the operator's current fixed-expiry rates independently of open trades."""
from alembic import op

revision = "venue_timed_option_terms"
down_revision = "venue_nile_withdrawals"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_timed_option_terms (
            id INTEGER PRIMARY KEY, revision BIGINT NOT NULL, rates JSONB NOT NULL,
            CONSTRAINT ck_timed_option_terms CHECK (id = 1 AND revision >= 0 AND jsonb_typeof(rates) = 'object')
        )
    """)
    op.execute("INSERT INTO exchange_timed_option_terms VALUES (1, 0, '{}'::jsonb) ON CONFLICT DO NOTHING")


def downgrade():
    # Earlier code would interpret these contracts as legacy European options.
    if op.get_bind().exec_driver_sql("""
        SELECT EXISTS (SELECT FROM exchange_trades WHERE plan ? 'timed_return_bps')
    """).scalar_one():
        raise RuntimeError("Timed option receipts require a compatible release")
