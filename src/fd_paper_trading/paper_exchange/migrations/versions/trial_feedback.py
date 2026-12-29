"""Pin cohort membership to the verified invitation, including legacy customers."""
from alembic import op

revision = "venue_89_feedback"
down_revision = "venue_87_customer"


def upgrade():
    op.execute("""
        ALTER TABLE exchange_trial_challenges
        ADD COLUMN IF NOT EXISTS batch varchar(40) NOT NULL DEFAULT 'default'
    """)


def downgrade():
    # V8.7 allows a different helpdesk access scope and rewrites invites
    # without the cohort. Older versions also allow open registration.
    if op.get_bind().exec_driver_sql("SELECT trial_mode FROM exchange_venue WHERE id=1").scalar_one() is not False:
        raise RuntimeError("Trial databases cannot roll back to open registration or unscoped support")
    # Retain additive metadata for ordinary venue round trips.
