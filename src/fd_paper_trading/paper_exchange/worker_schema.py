"""Per-process observations. Preserve the aggregate pulse for older consumers."""
from alembic import op


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS exchange_work.worker_instances (
            instance uuid PRIMARY KEY, deployment varchar(48), build varchar(40),
            external boolean NOT NULL, seen timestamptz NOT NULL
        )
    """)
    # A legacy client still upserts the shared row without an identity. Capture
    # the proposed values BEFORE conflict resolution so it cannot inherit the
    # previous worker's build or disappear behind the next healthy heartbeat.
    op.execute("""
        CREATE OR REPLACE FUNCTION exchange_work.worker_instance() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO exchange_work.worker_instances(instance, deployment, build, external, seen)
            VALUES (NEW.lease, NEW.deployment, NEW.build, NEW.external, NEW.seen)
            ON CONFLICT (instance) DO UPDATE
                SET deployment=EXCLUDED.deployment, build=EXCLUDED.build,
                    external=EXCLUDED.external, seen=EXCLUDED.seen;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE TRIGGER capture_worker BEFORE INSERT ON exchange_work.pulse
        FOR EACH ROW WHEN (NEW.service='worker') EXECUTE FUNCTION exchange_work.worker_instance()
    """)
    # Restrict observers to aggregate counters. A stale instance no longer
    # satisfies the required count. Mixed versions and unpinned legacy writers
    # are both mismatches when a target build has been elected.
    op.execute("""
        CREATE OR REPLACE VIEW exchange_work.worker_health AS
        SELECT count(*) AS live_workers,
               count(*) FILTER (WHERE a.build IS NULL OR w.seen > statement_timestamp()
                 OR (w.deployment,w.build,w.external) IS DISTINCT FROM
                    (a.deployment,a.build,a.external)) AS unverified_workers
        FROM exchange_work.worker_instances w
        LEFT JOIN exchange_work.pulse a ON a.service='api'
        WHERE w.seen >= statement_timestamp() - interval '30 seconds'
    """)
    op.execute("""
        DO $roles$
        BEGIN
          IF EXISTS (SELECT FROM information_schema.table_privileges WHERE table_schema='exchange_work'
              AND table_name='service_health' AND grantee='venue_observer' AND privilege_type='SELECT') THEN
            GRANT SELECT ON exchange_work.worker_health TO venue_observer;
          END IF;
          IF EXISTS (SELECT FROM information_schema.table_privileges WHERE table_schema='exchange_work'
              AND table_name='pulse' AND grantee='venue_worker' AND privilege_type='UPDATE') THEN
            GRANT SELECT, INSERT, UPDATE ON exchange_work.worker_instances TO venue_worker;
          END IF;
        END $roles$
    """)


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS capture_worker ON exchange_work.pulse")
    op.execute("DROP FUNCTION IF EXISTS exchange_work.worker_instance()")
    op.execute("DROP VIEW IF EXISTS exchange_work.worker_health")
    op.execute("DROP TABLE IF EXISTS exchange_work.worker_instances")
