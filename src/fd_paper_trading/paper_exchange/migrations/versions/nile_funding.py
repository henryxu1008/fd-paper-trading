"""Isolate TRON Nile test deposits from the practice ledger and production funds."""
from alembic import op

revision = "venue_nile_funding"
down_revision = "venue_identity_review"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_nile_addresses (
            user_id UUID PRIMARY KEY REFERENCES users(id),
            address VARCHAR(34) NOT NULL UNIQUE,
            contract VARCHAR(34) NOT NULL,
            created_at BIGINT NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_nile_claims (
            user_id UUID NOT NULL REFERENCES exchange_nile_addresses(user_id),
            tx_id VARCHAR(64) NOT NULL,
            state VARCHAR(12) NOT NULL,
            updated_at BIGINT NOT NULL,
            PRIMARY KEY (user_id, tx_id),
            CONSTRAINT ck_nile_claim_state CHECK (state IN ('pending','failed','unmatched','credited'))
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_nile_credits (
            tx_id VARCHAR(64) NOT NULL,
            log_index INTEGER NOT NULL,
            user_id UUID NOT NULL REFERENCES exchange_nile_addresses(user_id),
            block_number BIGINT NOT NULL,
            amount_atomic NUMERIC(78, 0) NOT NULL,
            PRIMARY KEY (tx_id, log_index),
            CONSTRAINT ck_nile_credit_value CHECK (amount_atomic > 0 AND log_index >= 0 AND block_number > 0)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_nile_claim_time ON exchange_nile_claims(updated_at, user_id, tx_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_nile_credit_owner ON exchange_nile_credits(user_id)")


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM exchange_nile_addresses)").scalar_one():
        raise RuntimeError("Allocated Nile addresses and their ledger require a compatible release")
