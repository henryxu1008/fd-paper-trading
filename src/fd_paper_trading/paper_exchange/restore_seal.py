"""V5.5 restore DDL. Also applied to staging before activating pre-Alembic dumps."""

RECOVERY_TABLE = """
CREATE TABLE IF NOT EXISTS exchange_work.recovery (
    owner UUID NOT NULL, binding VARCHAR(64) NOT NULL,
    recovery_id UUID NOT NULL, started_at BIGINT NOT NULL,
    pending UUID[] NOT NULL, after_revision BIGINT NOT NULL,
    missing_orders BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (owner, binding)
)
"""

# Preserve references across multiple restores, never the order body or authority.
GAP_TABLE = """
CREATE TABLE IF NOT EXISTS exchange_work.recovery_gaps (
    owner UUID NOT NULL, binding VARCHAR(64) NOT NULL, recovery_id UUID NOT NULL,
    request_id UUID NOT NULL, evidence VARCHAR(48), outcome VARCHAR(16), reviewed_at BIGINT, revision BIGINT,
    PRIMARY KEY (owner, binding, recovery_id, request_id)
)
"""

# Run only inside the staging transaction. No worker may process a claim
# copied from an earlier timeline. The next elected scheduler rebuilds due
# accounting work from wallet sequence numbers and reconciliation cursors.
SEAL = f"""
DO $seal$
BEGIN
    IF to_regclass('exchange_work.pulse') IS NOT NULL THEN
        DELETE FROM exchange_work.pulse;
    END IF;
    IF to_regclass('exchange_work.writer') IS NOT NULL THEN
        DELETE FROM exchange_work.writer;
    END IF;
    IF to_regclass('exchange_work.worker_instances') IS NOT NULL THEN
        DELETE FROM exchange_work.worker_instances;
    END IF;
    IF to_regclass('exchange_work.audit_totals') IS NOT NULL THEN
        DELETE FROM exchange_work.audit_totals;
    END IF;
    IF to_regclass('exchange_work.fd_pgqueuer') IS NOT NULL THEN
        DELETE FROM exchange_work.fd_pgqueuer;
        DELETE FROM exchange_work.fd_pgqueuer_log;
    END IF;
    CREATE SCHEMA IF NOT EXISTS exchange_work;
    {RECOVERY_TABLE};
    {GAP_TABLE};
    -- A second restore carries forward only the unresolved identifiers.
    -- Prior acknowledgements belong to a different snapshot and recovery id.
    CREATE TEMP TABLE rotated ON COMMIT DROP AS
        SELECT owner, binding, recovery_id AS previous, gen_random_uuid() AS current_id
        FROM exchange_work.recovery;
    INSERT INTO exchange_work.recovery_gaps(owner,binding,recovery_id,request_id)
        SELECT g.owner,g.binding,r.current_id,g.request_id FROM exchange_work.recovery_gaps g
        JOIN rotated r ON (g.owner,g.binding,g.recovery_id)=(r.owner,r.binding,r.previous);
    UPDATE exchange_work.recovery h SET recovery_id=r.current_id, started_at=extract(epoch FROM now())::bigint
        FROM rotated r WHERE (h.owner,h.binding)=(r.owner,r.binding);
    DROP TABLE rotated;
    IF to_regclass('exchange_venue_controls') IS NOT NULL THEN
        INSERT INTO exchange_work.recovery
        SELECT owner,binding,gen_random_uuid(),extract(epoch FROM now())::bigint,ARRAY[]::uuid[],0
        FROM exchange_venue_controls ON CONFLICT DO NOTHING;
    END IF;
    IF to_regclass('exchange_venue_orders') IS NOT NULL THEN
        UPDATE exchange_venue_orders SET busy_until=0 WHERE busy_until<>0;
        INSERT INTO exchange_work.recovery AS r
        SELECT owner,binding,gen_random_uuid(),extract(epoch FROM now())::bigint,
            coalesce(array_agg(request_id) FILTER (WHERE status NOT IN ('filled','canceled','rejected')),
                     ARRAY[]::uuid[]),0
        FROM exchange_venue_orders GROUP BY owner,binding
        ON CONFLICT (owner,binding) DO UPDATE SET pending=EXCLUDED.pending;
    END IF;
    IF to_regclass('exchange_venue_snapshots') IS NOT NULL THEN
        -- Preserve whether this was a reconciled statement *before* sealing.
        -- A second restore must not turn an incomplete snapshot into a clean one.
        UPDATE exchange_venue_snapshots SET busy_until=NULL,
          data=data || jsonb_build_object(
              'restore_clean', busy_until IS NULL AND data->>'ledger'='true' AND (
                  (data->>'complete'='true' AND data->>'matched'='true' AND data->'changes'='[]'::jsonb)
                  OR (data->>'restore_clean'='true' AND data->'changes'=jsonb_build_array('restore_required'))
              ),
              'complete',false,'matched',false,'changes',jsonb_build_array('restore_required')
          );
        INSERT INTO exchange_work.recovery
        SELECT user_id,binding,gen_random_uuid(),extract(epoch FROM now())::bigint,ARRAY[]::uuid[],revision
        FROM exchange_venue_snapshots
        ON CONFLICT (owner,binding) DO UPDATE SET after_revision=EXCLUDED.after_revision;
    END IF;
END $seal$;
"""
