"""Keep the provenance of every inserted history batch, including partial fills."""
from alembic import op

revision = "venue_58_history"
down_revision = "venue_57_diagnostics"


def upgrade():
    op.execute("ALTER TABLE exchange_candles ADD COLUMN IF NOT EXISTS revision bigint, "
               "ADD COLUMN IF NOT EXISTS recorded_at bigint")
    op.execute("CREATE INDEX IF NOT EXISTS ix_exchange_candles_revision "
               "ON exchange_candles (source, symbol, timeframe, revision)")


def downgrade():
    # Older binaries can append with null provenance. Retain existing evidence.
    pass
