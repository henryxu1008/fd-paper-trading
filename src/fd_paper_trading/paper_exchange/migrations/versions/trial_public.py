"""Permit completed public signups without creating redeemable invitations."""
from alembic import op

revision = "venue_93_public"
down_revision = "venue_92_manual"


def upgrade():
    # Fresh venues start with the current ORM checks. Upgrade the same
    # constraints in place on existing trials without rewriting any receipt.
    op.execute("""
        ALTER TABLE exchange_trial_challenges
            DROP CONSTRAINT ck_exchange_trial_purpose,
            DROP CONSTRAINT ck_trial_delivery,
            DROP CONSTRAINT IF EXISTS ck_trial_public,
            ADD CONSTRAINT ck_exchange_trial_purpose CHECK (purpose IN ('invite','reset','signup')),
            ADD CONSTRAINT ck_trial_delivery CHECK (
                delivery IN ('email','manual','public') AND
                (delivery <> 'manual' OR (purpose='invite' AND issued_by IS NOT NULL)) AND
                (email IS NOT NULL OR (delivery='manual' AND consumed_at IS NULL AND user_id IS NULL))),
            ADD CONSTRAINT ck_trial_public CHECK (
                (purpose='signup') = (delivery='public') AND
                (purpose <> 'signup' OR (user_id IS NOT NULL AND consumed_at IS NOT NULL AND
                 issued_by IS NULL AND revoked_at IS NULL AND initial_usdt=10000)))
    """)


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT trial_mode FROM exchange_venue WHERE id=1").scalar_one() is not False:
        raise RuntimeError("Trial databases cannot roll back to a version without public signup receipts")
    op.execute("""
        ALTER TABLE exchange_trial_challenges
            DROP CONSTRAINT ck_trial_public,
            DROP CONSTRAINT ck_exchange_trial_purpose,
            DROP CONSTRAINT ck_trial_delivery,
            ADD CONSTRAINT ck_exchange_trial_purpose CHECK (purpose IN ('invite','reset')),
            ADD CONSTRAINT ck_trial_delivery CHECK (
                delivery IN ('email','manual') AND
                (delivery='email' OR (purpose='invite' AND issued_by IS NOT NULL)) AND
                (email IS NOT NULL OR (delivery='manual' AND consumed_at IS NULL AND user_id IS NULL)))
    """)
