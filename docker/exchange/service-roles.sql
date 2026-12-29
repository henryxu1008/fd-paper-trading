-- One-shot provisioner. Only this container and the database share the
-- postgres Unix socket. No role secret in argv, image layers or API volumes.
\set ON_ERROR_STOP on
\set QUIET on
\pset format unaligned
\pset tuples_only on
\set worker_exists `test -s /worker-login/password && echo true || echo false`
\if :worker_exists
\else
SELECT replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')
\g /worker-login/password
\endif
\set observer_exists `test -s /observer-login/password && echo true || echo false`
\if :observer_exists
\else
SELECT replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')
\g /observer-login/password
\endif
\! chmod 0600 /worker-login/password /observer-login/password
\set worker_password `cat /worker-login/password`
\set observer_password `cat /observer-login/password`
SELECT length(:'worker_password')=64 AND length(:'observer_password')=64 AS valid \gset
\if :valid
\else
    SELECT 1/0;
\endif
BEGIN;
DO $roles$
BEGIN
    IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='venue_worker') THEN
        CREATE ROLE venue_worker LOGIN;
    END IF;
    IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='venue_observer') THEN
        CREATE ROLE venue_observer LOGIN;
    END IF;
END $roles$;
ALTER ROLE venue_worker PASSWORD :'worker_password';
ALTER ROLE venue_observer PASSWORD :'observer_password';
ALTER ROLE venue_observer SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA exchange_work TO venue_worker, venue_observer;
GRANT SELECT ON exchange_venue TO venue_worker, venue_observer;
GRANT SELECT ON exchange_work.health, exchange_work.service_health, exchange_work.worker_health TO venue_observer;
GRANT SELECT, INSERT, UPDATE ON exchange_work.audit_totals, exchange_work.worker_instances TO venue_worker;
GRANT SELECT ON exchange_schema_version, exchange_entries, exchange_wallets, exchange_trades,
    exchange_balances, exchange_holdings, exchange_copy_plans TO venue_worker;
GRANT SELECT, INSERT, UPDATE ON exchange_reconciliations, exchange_statements, exchange_work.pulse TO venue_worker;
GRANT SELECT, UPDATE, DELETE ON exchange_work.fd_pgqueuer TO venue_worker;
GRANT SELECT, INSERT, UPDATE ON exchange_work.fd_pgqueuer_log TO venue_worker;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA exchange_work TO venue_worker;
COMMIT;
