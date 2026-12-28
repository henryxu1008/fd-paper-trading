"""Maintain unread counts and a cache generation in the message transaction."""
from alembic import op

revision = "venue_751_feed"
down_revision = "venue_70_spaces"

# Transition tables aggregate a whole mark-through operation once per owner.
_EVENTS = {"insert": "NEW TABLE AS added", "delete": "OLD TABLE AS removed",
           "update": "OLD TABLE AS removed NEW TABLE AS added"}


def upgrade():
    op.execute("CREATE INDEX ix_fd_log_expiry ON exchange_work.fd_pgqueuer_log (created, id)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_inbox_state (
            user_id uuid PRIMARY KEY REFERENCES exchange_wallets(user_id) ON DELETE CASCADE,
            unread bigint NOT NULL, generation bigint NOT NULL
        )
    """)
    op.execute("LOCK TABLE exchange_messages IN SHARE ROW EXCLUSIVE MODE")
    # A restored unversioned archive can retain derived objects. Rebuild the
    # projection under the same lock as trigger installation.
    op.execute("DELETE FROM exchange_inbox_state")
    op.execute("""
        INSERT INTO exchange_inbox_state
        SELECT user_id, count(*) FILTER (WHERE read_at IS NULL), 1 FROM exchange_messages GROUP BY user_id
    """)
    for event, sources in _EVENTS.items():
        changes = []
        if event != "delete":
            changes.append("SELECT user_id, (read_at IS NULL)::int AS delta FROM added")
        if event != "insert":
            changes.append("SELECT user_id, -(read_at IS NULL)::int AS delta FROM removed")
        op.execute(f"""
            CREATE OR REPLACE FUNCTION exchange_inbox_{event}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO exchange_inbox_state AS s (user_id, unread, generation)
                SELECT user_id, sum(delta), 1 FROM ({" UNION ALL ".join(changes)}) changes
                GROUP BY user_id ORDER BY user_id
                ON CONFLICT (user_id) DO UPDATE
                    SET unread=s.unread + excluded.unread, generation=s.generation + 1;
                RETURN NULL;
            END $$
        """)
        op.execute(f"""
            CREATE OR REPLACE TRIGGER exchange_inbox_{event} AFTER {event} ON exchange_messages
            REFERENCING {sources} FOR EACH STATEMENT EXECUTE FUNCTION exchange_inbox_{event}()
        """)


def downgrade():
    # Counts are derived. Older releases keep all original messages and reads.
    for event in _EVENTS:
        op.execute(f"DROP TRIGGER exchange_inbox_{event} ON exchange_messages")
        op.execute(f"DROP FUNCTION exchange_inbox_{event}()")
    op.execute("DROP TABLE exchange_inbox_state")
    op.execute("DROP INDEX exchange_work.ix_fd_log_expiry")
