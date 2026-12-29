"""Sync spot shortcuts independently of wallets, orders and notifications."""
from alembic import op

revision = "venue_84_mobile"
down_revision = "venue_833_integrity"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_mobile_quick (
            user_id uuid PRIMARY KEY REFERENCES users(id), revision bigint NOT NULL CHECK (revision > 0),
            symbols varchar(12)[] NOT NULL CHECK (cardinality(symbols) BETWEEN 1 AND 6),
            amounts varchar(12)[] NOT NULL CHECK (cardinality(amounts) BETWEEN 1 AND 4)
        )
    """)


def downgrade():
    # Earlier applications ignore this additive table. Preserve the revision
    # and the values so stale drafts remain stale after a rollback and restart.
    pass
