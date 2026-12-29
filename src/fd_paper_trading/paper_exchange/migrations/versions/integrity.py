"""Fence writer handover and permanently retire explicitly withdrawn commands."""
from alembic import op

from fd_paper_trading.paper_exchange import worker_schema

revision = "venue_833_integrity"
down_revision = "venue_83_appeals"


def upgrade():
    worker_schema.upgrade()
    op.execute("""
        CREATE TABLE exchange_work.writer (
            singleton boolean PRIMARY KEY CHECK (singleton),
            lease uuid NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_closed_commands (
            user_id uuid NOT NULL REFERENCES users(id), request_id uuid NOT NULL,
            PRIMARY KEY(user_id, request_id)
        )
    """)
    op.execute("DROP TRIGGER IF EXISTS exchange_legacy_closed ON exchange_entries")
    op.execute("DROP FUNCTION IF EXISTS exchange_reject_closed()")


def downgrade():
    worker_schema.downgrade()
    op.execute("DROP TABLE exchange_work.writer")
    # Do not erase terminal withdrawals. Even an older application that
    # cannot display them must not book a late request after rollback.
    op.execute("""
        CREATE FUNCTION exchange_reject_closed() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT FROM exchange_closed_commands c
                       WHERE c.user_id=NEW.user_id AND c.request_id=NEW.request_id) THEN
                RAISE EXCEPTION 'withdrawn command' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER exchange_legacy_closed BEFORE INSERT OR UPDATE OF request_id ON exchange_entries
        FOR EACH ROW WHEN (NEW.request_id IS NOT NULL) EXECUTE FUNCTION exchange_reject_closed()
    """)
