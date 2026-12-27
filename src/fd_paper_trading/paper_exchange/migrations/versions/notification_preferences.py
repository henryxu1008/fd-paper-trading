"""Share notification filters across devices without sharing device permissions."""
from alembic import op

revision = "venue_64_notifications"
down_revision = "venue_58_history"


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_notification_preferences (
            user_id uuid PRIMARY KEY REFERENCES users(id), revision bigint NOT NULL,
            categories varchar(12)[] NOT NULL, quiet_start smallint, quiet_end smallint
        )
    """)


def downgrade():
    # V6.3 ignores this additive table. Keep opt-outs for the next upgrade.
    pass
