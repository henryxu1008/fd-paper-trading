"""Grant access only to future manual fills on one market, never to a wallet."""
from alembic import op

revision = "venue_102_channels"
down_revision = "venue_94_quotes"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_fill_channels (
            id VARCHAR(32) PRIMARY KEY, user_id UUID NOT NULL REFERENCES exchange_wallets(user_id),
            request_id UUID NOT NULL, product VARCHAR(12) NOT NULL, symbol VARCHAR(16) NOT NULL,
            after_sequence BIGINT NOT NULL, started_at BIGINT NOT NULL, ended_at BIGINT,
            CONSTRAINT uq_fill_channel_request UNIQUE (user_id, request_id),
            CONSTRAINT ck_fill_channel_scope CHECK (product IN ('spot','futures') AND after_sequence >= 0)
        )
    """)
    op.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_fill_channel_owner
                  ON exchange_fill_channels(user_id) WHERE ended_at IS NULL""")
    op.execute("""CREATE INDEX IF NOT EXISTS ix_fill_channel_latest
                  ON exchange_fill_channels(started_at, id) WHERE ended_at IS NULL""")


def downgrade():
    # Older workers do not understand contract plan inventory or consent.
    # Keep previous grant receipts to prevent a delayed request reviving one.
    db = op.get_bind()
    if db.exec_driver_sql("SELECT trial_mode FROM exchange_venue WHERE id=1").scalar_one() is not False:
        raise RuntimeError("Trial databases cannot roll back to a release without channel consent")
    if db.exec_driver_sql("SELECT EXISTS (SELECT FROM exchange_fill_channels WHERE ended_at IS NULL) "
                          "OR EXISTS (SELECT FROM exchange_copy_plans WHERE spec->>'mode' = 'fills')").scalar_one():
        raise RuntimeError("Fill channels or copy history require a compatible release")
