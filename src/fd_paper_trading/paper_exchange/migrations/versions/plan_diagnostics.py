"""Optional execution evidence, independent of plan parameters and the journal."""
from alembic import op

revision = "venue_57_diagnostics"
down_revision = "venue_553_replacements"


def upgrade():
    op.execute("ALTER TABLE exchange_copy_plans ADD COLUMN IF NOT EXISTS diagnostics jsonb")
    op.execute("ALTER TABLE exchange_venue_audit ADD COLUMN IF NOT EXISTS diagnosis jsonb")


def downgrade():
    # Like replacement lineage, keep observations across a binary rollback.
    # Earlier versions neither require nor write either nullable column.
    pass
