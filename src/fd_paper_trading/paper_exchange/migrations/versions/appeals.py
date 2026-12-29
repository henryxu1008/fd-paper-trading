"""Retain moderation evidence and index the trader copy archive."""
from alembic import op

revision = "venue_83_appeals"
down_revision = "venue_751_feed"


def upgrade():
    # Fresh installs run create_all before Alembic. Older installs and
    # standalone upgrades run this revision on existing community tables.
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_exchange_trader_archive
        ON exchange_copy_plans (user_id, started_at, id)
        WHERE status = 'STOPPED' AND spec->>'origin' = 'trader'
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_social_appeals (
            id bigint PRIMARY KEY REFERENCES exchange_social_reports(id),
            item_id bigint NOT NULL REFERENCES exchange_social_items(id),
            hide_id bigint NOT NULL UNIQUE REFERENCES exchange_audit(id),
            policy varchar(16) NOT NULL CHECK (policy IN ('spam','abuse','misleading','other')),
            status varchar(12) NOT NULL CHECK (status IN ('hidden','pending','restored','upheld')),
            reason varchar(200) CHECK (char_length(reason) BETWEEN 3 AND 200),
            appealed_at bigint,
            review_id bigint UNIQUE REFERENCES exchange_audit(id),
            CHECK ((status = 'hidden') = (reason IS NULL) AND (reason IS NULL) = (appealed_at IS NULL)),
            CHECK ((status IN ('restored','upheld')) = (review_id IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_exchange_social_appeals_queue ON exchange_social_appeals(status, id)
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_exchange_social_active_hide
        ON exchange_social_appeals(item_id) WHERE status <> 'restored'
    """)
    # A single hide resolves multiple reports. Only the selected report
    # has an audit target. Never publish historic staff notes as a reason.
    # The latest recorded hide also covers new decisions during a rollback.
    op.execute("""
        INSERT INTO exchange_social_appeals (id, item_id, hide_id, policy, status)
        SELECT DISTINCT ON (i.id) r.id, i.id, a.id, 'other', 'hidden'
        FROM exchange_social_items i
        JOIN exchange_social_reports r ON r.item_id = i.id AND r.status = 'hidden'
        JOIN exchange_audit a ON a.action = 'social_hide'
            AND a.target = 'social/' || i.id || '/report/' || r.id
        WHERE i.hidden
        ORDER BY i.id, a.id DESC
        ON CONFLICT (id) DO NOTHING
    """)


def downgrade():
    # Previous releases still read the original reports and item visibility.
    # Keep private submissions and both audit links intact for re-upgrade.
    op.execute("DROP INDEX IF EXISTS ix_exchange_trader_archive")
