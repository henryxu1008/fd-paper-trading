"""Ship V5.2 and V5.3 on top of the V5.5 schema already released."""
from alembic import op

revision = "venue_55_risk_quant"
down_revision = "venue_55"


def upgrade():
    # Unversioned stores first bootstrap their current ORM metadata. The
    # same revision also upgrades a deployed V5.5 without a create_all.
    op.execute("ALTER TABLE exchange_venue_plans ADD COLUMN IF NOT EXISTS source_release uuid")
    op.execute("ALTER TABLE exchange_venue_plans ADD COLUMN IF NOT EXISTS grant_id uuid NOT NULL DEFAULT gen_random_uuid()")
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_portfolio_policies (
            owner uuid PRIMARY KEY REFERENCES users(id), revision uuid NOT NULL,
            members jsonb NOT NULL, limits jsonb NOT NULL, peak varchar(112) NOT NULL,
            failures jsonb NOT NULL, tripped varchar(24), since bigint NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_strategy_versions (
            plan_id uuid REFERENCES exchange_copy_plans(id), number integer NOT NULL,
            definition jsonb NOT NULL, digest varchar(64) NOT NULL, created_at bigint NOT NULL,
            PRIMARY KEY (plan_id, number),
            CONSTRAINT uq_exchange_strategy_definition UNIQUE (plan_id, digest)
        )
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_strategy_decisions (
            plan_id uuid REFERENCES exchange_copy_plans(id), release uuid NOT NULL, bar_end bigint NOT NULL,
            version integer NOT NULL, shadow boolean NOT NULL, sequence bigint, inputs jsonb NOT NULL,
            digest varchar(64) NOT NULL, result jsonb NOT NULL,
            PRIMARY KEY (plan_id, release, bar_end)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_exchange_strategy_recent ON exchange_strategy_decisions (plan_id, bar_end)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_strategy_actions (
            owner uuid REFERENCES users(id), request_id uuid NOT NULL,
            plan_id uuid NOT NULL REFERENCES exchange_copy_plans(id), kind varchar(16) NOT NULL,
            command jsonb NOT NULL, result jsonb NOT NULL, at bigint NOT NULL, PRIMARY KEY (owner, request_id)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_exchange_strategy_audit ON exchange_strategy_actions (plan_id, at)")
    # Old grants cannot delegate an unreviewed strategy version.
    op.execute("""
        UPDATE exchange_venue_plans SET status='paused'
        WHERE kind='strategy' AND status='active' AND source_release IS NULL
    """)


def downgrade():
    # Additive compatibility. Old readers ignore these records. Never lose a
    # high-water mark, version history, or the exact inputs to a decision.
    affected = """owner IN (SELECT owner FROM exchange_portfolio_policies
        UNION SELECT owner FROM exchange_venue_plans WHERE source_release IS NOT NULL)"""
    op.execute(f"UPDATE exchange_venue_plans SET status='paused' WHERE status='active' AND {affected}")
    op.execute(f"UPDATE exchange_venue_controls SET permit=NULL, epoch=gen_random_uuid(), "
               f"keys_version=NULL, keys_checked_at=NULL WHERE {affected}")
