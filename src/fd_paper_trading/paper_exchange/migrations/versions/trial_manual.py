"""One-use manual seats and an immutable opening balance for each practice wallet."""
from alembic import op

revision = "venue_92_manual"
down_revision = "venue_90_privacy"


def upgrade():
    # Fresh venues already have the ORM definition. Historical drills retain
    # additive columns, so only create constraints absent on this relation.
    op.execute("""
        ALTER TABLE exchange_trial_challenges
            ALTER COLUMN email DROP NOT NULL,
            ADD COLUMN IF NOT EXISTS delivery varchar(8) NOT NULL DEFAULT 'email',
            ADD COLUMN IF NOT EXISTS initial_usdt integer NOT NULL DEFAULT 10000
    """)
    op.execute("ALTER TABLE exchange_wallets ADD COLUMN IF NOT EXISTS initial_usdt integer NOT NULL DEFAULT 10000")
    op.execute("""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='exchange_trial_challenges'::regclass
                         AND conname='ck_trial_delivery') THEN
            ALTER TABLE exchange_trial_challenges ADD CONSTRAINT ck_trial_delivery CHECK (
              delivery IN ('email','manual') AND
              (delivery='email' OR (purpose='invite' AND issued_by IS NOT NULL)) AND
              (email IS NOT NULL OR (delivery='manual' AND consumed_at IS NULL AND user_id IS NULL)));
          END IF;
          IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='exchange_trial_challenges'::regclass
                         AND conname='ck_trial_initial_usdt') THEN
            ALTER TABLE exchange_trial_challenges ADD CONSTRAINT ck_trial_initial_usdt
              CHECK (initial_usdt BETWEEN 1 AND 1000000);
          END IF;
          IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='exchange_wallets'::regclass
                         AND conname='ck_wallet_initial_usdt') THEN
            ALTER TABLE exchange_wallets ADD CONSTRAINT ck_wallet_initial_usdt
              CHECK (initial_usdt BETWEEN 1 AND 1000000);
          END IF;
        END $$;
    """)


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT trial_mode FROM exchange_venue WHERE id=1").scalar_one() is not False:
        raise RuntimeError("Trial databases cannot roll back to open registration or fixed wallet grants")
