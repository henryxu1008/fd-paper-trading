"""Index stopped strategies for owner-scoped archive pagination."""
from alembic import op

revision = "venue_552_archive"
down_revision = "venue_55_risk_quant"


def upgrade():
    # Fresh stores already have this index from ExchangeBase.metadata.
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_exchange_strategy_archive
        ON exchange_copy_plans (user_id, started_at, id)
        WHERE status = 'STOPPED' AND spec->>'origin' = 'strategy' AND spec ? 'params'
    """)


def downgrade():
    op.drop_index("ix_exchange_strategy_archive", table_name="exchange_copy_plans")
