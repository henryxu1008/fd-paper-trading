"""Add a separate real-money USDT ledger without importing simulated balances."""

from alembic import op

revision = "venue_real_usdt_funding"
down_revision = "venue_timed_option_terms"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_real_usdt_accounts (
            user_id UUID PRIMARY KEY REFERENCES users(id), available NUMERIC(24,0) NOT NULL,
            held NUMERIC(24,0) NOT NULL, CONSTRAINT ck_real_usdt_balance CHECK (available >= 0 AND held >= 0)
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_real_usdt_requests (
            id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES exchange_real_usdt_accounts(user_id),
            kind VARCHAR(12) NOT NULL, state VARCHAR(12) NOT NULL, amount_atomic NUMERIC(24,0) NOT NULL,
            provider VARCHAR(64) NOT NULL, ticket_id INTEGER, deposit_address VARCHAR(34) UNIQUE,
            destination VARCHAR(34), created_at BIGINT NOT NULL, reviewed_at BIGINT,
            reviewer_id UUID REFERENCES users(id), reason VARCHAR(160),
            CONSTRAINT ck_real_usdt_amount CHECK (amount_atomic > 0),
            CONSTRAINT ck_real_usdt_request CHECK (
                (kind='deposit' AND state IN ('pending','credited') AND ticket_id IS NOT NULL AND
                 ticket_id > 0 AND deposit_address IS NOT NULL AND destination IS NULL) OR
                (kind='withdrawal' AND state IN ('pending','approved','rejected','paid') AND
                 ticket_id IS NULL AND deposit_address IS NULL AND destination IS NOT NULL) OR
                (kind='order' AND state IN ('reserved','released','spent') AND
                 ticket_id IS NULL AND deposit_address IS NULL AND destination IS NULL))
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_real_usdt_owner ON exchange_real_usdt_requests (user_id, created_at, id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_real_usdt_queue ON exchange_real_usdt_requests (kind, state, created_at, id)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_real_usdt_proofs (
            tx_id VARCHAR(64) NOT NULL, log_index INTEGER NOT NULL,
            request_id UUID NOT NULL UNIQUE REFERENCES exchange_real_usdt_requests(id),
            PRIMARY KEY (tx_id, log_index), CONSTRAINT ck_real_usdt_log CHECK (log_index >= 0)
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_real_usdt_entries (
            request_id UUID NOT NULL REFERENCES exchange_real_usdt_requests(id), event VARCHAR(12) NOT NULL,
            available_delta NUMERIC(24,0) NOT NULL, held_delta NUMERIC(24,0) NOT NULL,
            actor_id UUID NOT NULL REFERENCES users(id), created_at BIGINT NOT NULL,
            PRIMARY KEY (request_id, event)
        )
    """)


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT FROM exchange_real_usdt_requests)").scalar_one():
        raise RuntimeError("Real USDT records require a compatible release")
    for table in ("entries", "proofs", "requests", "accounts"):
        op.execute(f"DROP TABLE exchange_real_usdt_{table}")
