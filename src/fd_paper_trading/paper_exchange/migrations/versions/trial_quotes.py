"""Bind live quotes to trial venues without changing the simulated execution source."""
from alembic import op

revision = "venue_94_quotes"
down_revision = "venue_93_public"


def upgrade():
    # Only the first elected API can opt in, after checking existing exposure.
    op.execute("ALTER TABLE exchange_venue ADD COLUMN IF NOT EXISTS trial_live_quotes boolean NOT NULL DEFAULT false")
    op.execute("""
        ALTER TABLE exchange_venue
            DROP CONSTRAINT IF EXISTS ck_trial_live_quotes,
            ADD CONSTRAINT ck_trial_live_quotes CHECK (
                NOT trial_live_quotes OR (trial_mode AND source = 'local_synthetic')
            )
    """)


def downgrade():
    # Legacy applications do not check this binding. Keep the additive column
    # for ordinary databases, consistent with the earlier trial migrations.
    trial = op.get_bind().exec_driver_sql(
        "SELECT trial_mode OR trial_live_quotes FROM exchange_venue WHERE id=1"
    ).scalar_one()
    if trial is not False:
        raise RuntimeError("Trial databases cannot roll back to a version without quote admission")
