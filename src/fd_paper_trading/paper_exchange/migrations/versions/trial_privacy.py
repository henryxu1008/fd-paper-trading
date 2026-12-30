"""Persist irreversible closure separately from reversible account suspension."""
from alembic import op

revision = "venue_90_privacy"
down_revision = "venue_89_feedback"


def upgrade():
    op.execute("ALTER TABLE exchange_trial_challenges ADD COLUMN IF NOT EXISTS retired_at bigint")


def downgrade():
    # An older administrator console can re-enable a closed customer.
    if op.get_bind().exec_driver_sql("SELECT trial_mode FROM exchange_venue WHERE id=1").scalar_one() is not False:
        raise RuntimeError("Trial databases cannot roll back to open registration or reversible closure")
    # Ordinary venues retain additive columns across rollback drills.
