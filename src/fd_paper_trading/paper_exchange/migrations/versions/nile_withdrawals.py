"""Persist test-only withdrawal reservations and independently verified payout claims."""
from alembic import op

revision = "venue_nile_withdrawals"
down_revision = "venue_nile_funding"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_nile_withdrawals (
            id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES exchange_nile_addresses(user_id),
            destination VARCHAR(34) NOT NULL, amount_atomic NUMERIC(24,0) NOT NULL,
            state VARCHAR(12) NOT NULL, created_at BIGINT NOT NULL,
            reviewer_id UUID REFERENCES users(id), reviewed_at BIGINT, reason VARCHAR(160),
            payout_address VARCHAR(34), tx_id VARCHAR(64), paid_block BIGINT,
            CONSTRAINT ck_nile_withdrawal_amount CHECK (amount_atomic > 0),
            CONSTRAINT ck_nile_withdrawal_state CHECK (
                state IN ('pending','rejected','approved','confirming','failed','mismatch','paid'))
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_nile_payout_proofs (
            tx_id VARCHAR(64) PRIMARY KEY, withdrawal_id UUID NOT NULL REFERENCES exchange_nile_withdrawals(id)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_nile_withdrawal_owner ON exchange_nile_withdrawals (user_id, created_at, id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_nile_withdrawal_queue ON exchange_nile_withdrawals (state, created_at, id)")


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM exchange_nile_withdrawals)").scalar_one():
        raise RuntimeError("Nile withdrawal reservations require a compatible release")
