"""Bind admission policy to the venue and store one challenge per purpose and recipient."""
from alembic import op

revision = "venue_87_customer"
down_revision = "venue_84_mobile"


def upgrade():
    op.execute("ALTER TABLE exchange_venue ADD COLUMN IF NOT EXISTS trial_mode BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_trial_challenges (
            id uuid PRIMARY KEY,
            email varchar(254) NOT NULL,
            purpose varchar(8) NOT NULL,
            digest varchar(64) NOT NULL,
            created_at bigint NOT NULL,
            expires_at bigint NOT NULL,
            consumed_at bigint,
            revoked_at bigint,
            user_id uuid REFERENCES users(id),
            issued_by uuid REFERENCES users(id),
            CONSTRAINT uq_exchange_trial_recipient UNIQUE (purpose, email),
            CONSTRAINT uq_exchange_trial_digest UNIQUE (digest),
            CONSTRAINT ck_exchange_trial_purpose CHECK (purpose IN ('invite', 'reset')),
            CONSTRAINT ck_exchange_trial_reset CHECK (purpose <> 'reset' OR user_id IS NOT NULL),
            CONSTRAINT ck_exchange_trial_expiry CHECK (expires_at > created_at),
            CONSTRAINT ck_exchange_trial_digest CHECK (length(digest) = 64)
        )
    """)
    op.execute("""CREATE INDEX IF NOT EXISTS ix_exchange_trial_issued
                  ON exchange_trial_challenges (purpose, created_at, id)""")


def downgrade():
    # Old binaries admit public signup. Never mark a trial database compatible
    # with them, even if Alembic was invoked outside the operator CLI.
    if op.get_bind().exec_driver_sql("SELECT trial_mode FROM exchange_venue WHERE id=1").scalar_one() is not False:
        raise RuntimeError("Trial databases cannot roll back to open registration")
    # Ordinary venues retain the additive table and the original mode.
