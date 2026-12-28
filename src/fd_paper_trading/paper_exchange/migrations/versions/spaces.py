"""Assign a permanent, non-secret identity to a local practice database."""
from alembic import op

revision = "venue_70_spaces"
down_revision = "venue_651_operations"
branch_labels = None
depends_on = None


def upgrade():
    # Older applications ignore this column. Do not rotate it after rollback.
    op.execute("ALTER TABLE exchange_venue ADD COLUMN IF NOT EXISTS workspace_id "
               "uuid NOT NULL DEFAULT gen_random_uuid()")
    op.execute("CREATE INDEX IF NOT EXISTS ix_exchange_copy_receipts "
               "ON exchange_entries (user_id, (detail->>'copy_id'), sequence) WHERE trade_id IS NULL")


def downgrade():
    # Restore/upgrade and active/standby must agree on the same database identity.
    pass
