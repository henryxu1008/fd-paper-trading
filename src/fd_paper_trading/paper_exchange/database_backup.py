"""Offline operator tool. Never imported into the HTTP application.

Only an authenticated dump from this venue can enter pg_restore. Verify in a
disposable database first. Activation requires a stopped app and retains the
old database under a new name, without dropping tables or terminating clients.
"""

import argparse
import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select, text

from ..persistence.base import create_database
from .accounting import inspect_wallet
from .authenticator import Authenticator
from .models import Entry, Holding, Trade, Wallet
from .ops_identity import VENUE_IDENTITY, verify_venue
from .restore_seal import SEAL

DATABASE = "paper_trading_local"
IMAGE = "postgres:17.2-alpine"
# Fernet authenticates a whole message in memory. Keep the local operator path bounded.
LIMIT = 128 * 1024 * 1024


class BackupError(RuntimeError):
    pass


def _require_venue(row, source):
    try:
        verify_venue(row, source, legacy=True)
    except (RuntimeError, ValueError) as exc:
        raise BackupError(str(exc)) from None


def _docker(*args, data=None, env=None, timeout=300):
    result = subprocess.run(["docker", *args], input=data, capture_output=True, env=env, timeout=timeout)
    if result.returncode:
        # Neither database rows nor possibly sensitive pg_restore statements belong in logs.
        raise BackupError(f"Docker {args[0]} failed. Check the local container, database and disk space.")
    return result.stdout


def pin_local_docker():
    # A container published to loopback on a remote daemon isn't local.
    # Pin the selected socket for this CLI process for the entire operation.
    host = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    if not host:
        host = _docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").decode().strip()
    if not host.startswith(("npipe:////./pipe/", "unix:///")):
        raise BackupError("Use a local Docker socket or Windows named pipe for recovery.")
    os.environ.pop("DOCKER_CONTEXT", None)
    os.environ["DOCKER_HOST"] = host


@dataclass(frozen=True)
class Instance:
    container: str
    source: str
    app_port: int | None

    def sql(self, statement, database=DATABASE):
        return _docker("exec", self.container, "psql", "-X", "-U", "postgres", "-d", database,
                       "-v", "ON_ERROR_STOP=1", "-Atc", statement).decode().strip()

    def require_source(self, database=DATABASE):
        # Check the original before dump or activation and every staging copy
        # before it can advance to reconciliation or a database swap.
        actual = self.sql(VENUE_IDENTITY, database)
        _require_venue(json.loads(actual or "null"), self.source)

    def require_offline(self):
        if self.app_port is not None:
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", self.app_port)) == 0:
                    raise BackupError("Stop the exchange application before activation. Keep PostgreSQL running.")
        if self.sql("SELECT count(*) FROM pg_stat_activity WHERE datname = 'paper_trading_local'", "postgres") != "0":
            raise BackupError("Close database clients before activation.")

    def restore(self, dump, database=DATABASE):
        _docker("exec", "-i", self.container, "pg_restore", "-U", "postgres", "-d", database,
                "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction", data=dump)
        self.require_source(database)
        # pg_restore on PostgreSQL 17 does not repopulate planner statistics.
        # Refresh staging before reconciliation or activation, while offline.
        self.sql("ANALYZE", database)

    def _gaps(self, staged):
        """Stream identifiers and wallet cursors only. Never copy orders or authority from the old DB."""
        inventory = "SELECT user_id,NULL::text,NULL::uuid,sequence::bigint FROM exchange_wallets"
        if self.sql("SELECT to_regclass('exchange_venue_orders') IS NOT NULL") == "t":
            inventory += " UNION ALL SELECT owner,binding::text,request_id,NULL::bigint FROM exchange_venue_orders"
        if self.sql("SELECT to_regclass('exchange_work.recovery') IS NOT NULL") == "t":
            known = "0"
            if self.sql("SELECT to_regclass('exchange_work.recovery_gaps') IS NOT NULL") == "t":
                inventory += """ UNION ALL SELECT g.owner,g.binding::text,g.request_id,NULL::bigint
                    FROM exchange_work.recovery_gaps g JOIN exchange_work.recovery r
                    USING (owner,binding,recovery_id)"""
                known = """(SELECT count(*) FROM exchange_work.recovery_gaps g
                    WHERE (g.owner,g.binding,g.recovery_id)=(r.owner,r.binding,r.recovery_id))"""
            # A count-only legacy hold must not become a verified empty list.
            inventory += f""" UNION ALL SELECT r.owner,r.binding::text,NULL::uuid,r.missing_orders-{known}
                FROM exchange_work.recovery r WHERE r.missing_orders>{known}"""
        missing = "p.binding IS NOT NULL AND p.request_id IS NOT NULL"
        if self.sql("SELECT to_regclass('exchange_venue_orders') IS NOT NULL", staged) == "t":
            missing += """ AND NOT EXISTS (SELECT FROM exchange_venue_orders o
                WHERE (o.owner,o.binding,o.request_id)=(p.owner,p.binding,p.request_id))"""
        compare = f"""
            CREATE TEMP TABLE missing_ids AS SELECT DISTINCT p.owner,p.binding,p.request_id
                FROM prior p WHERE {missing};
            CREATE TEMP TABLE absent AS
                SELECT owner,binding,sum(n)::bigint AS n, sum(unidentified)::bigint AS unidentified FROM (
                    SELECT owner,binding,count(*) AS n,0 AS unidentified FROM missing_ids GROUP BY owner,binding
                    UNION ALL
                    SELECT owner,binding,seq,seq FROM prior WHERE binding IS NOT NULL AND request_id IS NULL
                ) a GROUP BY owner,binding;
            INSERT INTO exchange_work.recovery AS r
                (owner,binding,recovery_id,started_at,pending,after_revision,missing_orders)
            SELECT a.owner,a.binding,gen_random_uuid(),extract(epoch FROM now())::bigint,ARRAY[]::uuid[],0,0
                FROM absent a JOIN users u ON u.id=a.owner ON CONFLICT DO NOTHING;
            CREATE TEMP TABLE unknown_gaps AS
                SELECT r.owner,r.binding,greatest(a.unidentified,r.missing_orders-count(g.request_id)) AS n
                FROM absent a JOIN exchange_work.recovery r USING (owner,binding)
                LEFT JOIN exchange_work.recovery_gaps g USING (owner,binding,recovery_id)
                GROUP BY r.owner,r.binding,a.unidentified,r.missing_orders;
            INSERT INTO exchange_work.recovery_gaps(owner,binding,recovery_id,request_id)
                SELECT m.owner,m.binding,r.recovery_id,m.request_id FROM missing_ids m
                JOIN exchange_work.recovery r USING (owner,binding) ON CONFLICT DO NOTHING;
            UPDATE exchange_work.recovery r SET missing_orders=u.n + (
                SELECT count(*) FROM exchange_work.recovery_gaps g
                WHERE (g.owner,g.binding,g.recovery_id)=(r.owner,r.binding,r.recovery_id))
                FROM unknown_gaps u WHERE (r.owner,r.binding)=(u.owner,u.binding);
            SELECT json_build_object(
                'missing_entries', (SELECT coalesce(sum(greatest(p.seq-coalesce(w.sequence,0),0)),0)
                    FROM prior p LEFT JOIN exchange_wallets w ON p.owner=w.user_id WHERE p.binding IS NULL AND p.seq IS NOT NULL),
                'missing_orders', (SELECT coalesce(sum(n),0) FROM absent),
                'unassigned_orders', (SELECT coalesce(sum(n),0) FROM absent a
                    WHERE NOT EXISTS (SELECT FROM users u WHERE u.id=a.owner)),
                'held_accounts', (SELECT count(*) FROM exchange_work.recovery)
            );
        """
        # Same cluster and scalar column types. COPY streams into a temporary
        # table without putting any row data in arguments, files or logs.
        psql = ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d"]
        with subprocess.Popen(["docker", "exec", self.container, *psql, DATABASE, "-c",
                               f"COPY ({inventory}) TO STDOUT WITH (FORMAT binary)"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as source:
            try:
                result = subprocess.run([
                    "docker", "exec", "-i", self.container, *psql, staged,
                    "-c", "CREATE TEMP TABLE prior(owner uuid,binding text,request_id uuid,seq bigint)",
                    "-c", "COPY prior FROM STDIN WITH (FORMAT binary)", "-c", compare,
                ], stdin=source.stdout, capture_output=True, timeout=300)
            finally:
                source.stdout.close()
                if source.poll() is None:
                    try:
                        source.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        source.kill()
            if source.returncode != 0 or result.returncode != 0:
                raise BackupError("Could not compare the old and staged venue.")
        return json.loads(result.stdout)

    def activate(self, dump, *, measurements=None):
        started = time.monotonic()
        self.require_source()
        self.require_offline()
        tag = uuid4().hex
        staged, saved = f"paper_staged_{tag}", f"paper_previous_{tag}"
        # Refuse to rename the running database. Both renames are one transaction.
        self.sql(f'CREATE DATABASE "{staged}" TEMPLATE template0', "postgres")
        try:
            self.restore(dump, staged)
            # A point-in-time restore must not revive tokens or single-use
            # recovery codes that have since been spent. Only change staging.
            self.sql("""
                BEGIN;
                UPDATE api_tokens SET revoked_at = now() WHERE revoked_at IS NULL;
                DO $cleanup$
                BEGIN
                    IF to_regclass('exchange_trial_challenges') IS NOT NULL THEN
                        UPDATE exchange_trial_challenges SET revoked_at = floor(extract(epoch FROM now()))
                          WHERE revoked_at IS NULL AND consumed_at IS NULL;
                    END IF;
                    IF to_regclass('exchange_developer_keys') IS NOT NULL THEN
                        UPDATE exchange_developer_keys SET revoked_at = floor(extract(epoch FROM now()))
                          WHERE revoked_at IS NULL;
                    END IF;
                    IF to_regclass('exchange_webhooks') IS NOT NULL THEN
                        UPDATE exchange_webhooks SET sealed = NULL, lease = NULL, lease_until = NULL,
                          next_attempt = NULL WHERE sealed IS NOT NULL;
                    END IF;
                    -- Restore observations and unresolved orders, never the authority to
                    -- initiate trades. Do not set halted: that would request cancellation.
                    IF to_regclass('exchange_venue_controls') IS NOT NULL THEN
                        UPDATE exchange_venue_controls SET permit = NULL WHERE permit IS NOT NULL;
                        IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
                                   AND table_name = 'exchange_venue_controls' AND column_name = 'keys_version') THEN
                            UPDATE exchange_venue_controls SET keys_version = NULL, keys_checked_at = NULL;
                        END IF;
                    END IF;
                    IF to_regclass('exchange_demo_rehearsals') IS NOT NULL THEN
                        DELETE FROM exchange_demo_rehearsals WHERE started_at IS NULL;
                        UPDATE exchange_demo_rehearsals SET invalidated = true;
                    END IF;
                    IF to_regclass('exchange_venue_plans') IS NOT NULL THEN
                        UPDATE exchange_venue_plans SET status = 'paused' WHERE status = 'active';
                    END IF;
                END $cleanup$;
                DELETE FROM exchange_sessions;
                DELETE FROM exchange_recovery;
                DELETE FROM exchange_authenticators WHERE last_counter IS NULL;
                UPDATE exchange_authenticators SET backup_digests = '{}';
            """ + SEAL + "COMMIT;", staged)
            gaps = self._gaps(staged)
            self.require_offline()
            self.sql(f'BEGIN; ALTER DATABASE {DATABASE} RENAME TO "{saved}"; '
                     f'ALTER DATABASE "{staged}" RENAME TO {DATABASE}; COMMIT', "postgres")
        except (BackupError, subprocess.SubprocessError) as exc:
            raise BackupError(f"Activation did not complete normally. Inspect {staged} and {saved} before retrying.") from exc
        if measurements is not None:
            measurements.update(gaps, activation_ms=round((time.monotonic() - started) * 1000))
        return saved


def local_instance(public):
    name = "paper-trading-public-pg" if public else "paper-trading-exchange-pg"
    port = 39082 if public else 38982
    identity = _docker("inspect", "--format", '{{.Id}} {{index .Config.Labels "com.paper-trading.local"}}',
                       name).decode().strip()
    if not re.fullmatch(r"[a-f0-9]{64} 1", identity):
        raise BackupError("Not an owned local exchange database.")
    container = identity.split()[0]
    if _docker("port", container, "5432/tcp").decode().strip() != f"127.0.0.1:{port}":
        raise BackupError("Unexpected container binding.")
    return Instance(container, "public" if public else "local_synthetic", app_port=39081 if public else 38981)


def _prefix(source):
    return f"FD-PAPER-V1/{source}\n".encode()


def save(target, file: Path, box: Fernet):
    target.require_source()
    if target.sql("SELECT to_regclass('exchange_reconciliations') IS NOT NULL AND "
                  "to_regclass('exchange_statements') IS NOT NULL") != "t":
        raise BackupError("Start this venue once with V2.8 or later before creating a backup.")
    # Use a single consistent PostgreSQL snapshot including the account and its journal.
    with subprocess.Popen(["docker", "exec", target.container, "pg_dump", "-U", "postgres", "-Fc",
                           "--no-owner", "--no-privileges", DATABASE], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        dump = proc.stdout.read(LIMIT + 1)
        if len(dump) > LIMIT:
            proc.kill()
            raise BackupError("Compressed database exceeds the 128 MiB local archive limit.")
        if proc.wait() or not dump.startswith(b"PGDMP"):
            raise BackupError("No complete PostgreSQL dump received.")
    token = box.encrypt(_prefix(target.source) + dump)
    with file.open("xb") as out:
        out.write(token)
        out.flush()
        os.fsync(out.fileno())


def read(file: Path, box: Fernet, source):
    if file.stat().st_size > (LIMIT * 4 // 3 + 4096):
        raise BackupError("Archive too large.")
    try:
        raw = box.decrypt(file.read_bytes())
    except InvalidToken:
        raise BackupError("Archive rejected. Check its integrity and the venue's local backup key.") from None
    prefix = _prefix(source)
    if not raw.startswith(prefix + b"PGDMP"):
        raise BackupError("Unsupported archive or different venue.")
    return raw[len(prefix):]


@contextmanager
def isolated(source):
    """No user volumes, fixed ports or connectivity to the live database required."""
    password = secrets.token_hex(32)
    container = _docker(
        "run", "--pull", "never", "--rm", "-d", "--publish", "127.0.0.1::5432",
        "--tmpfs", "/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD", "-e", f"POSTGRES_DB={DATABASE}", IMAGE,
        env={**os.environ, "POSTGRES_PASSWORD": password},
    ).decode().strip()
    if not re.fullmatch("[a-f0-9]{64}", container):
        raise BackupError("Could not identify the temporary PostgreSQL instance.")
    try:
        binding = _docker("port", container, "5432/tcp").decode().strip()
        if not re.fullmatch(r"127\.0\.0\.1:\d+", binding):
            raise BackupError("Unexpected recovery container port.")
        for _ in range(40):
            try:
                _docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", DATABASE)
                break
            except BackupError:
                time.sleep(0.5)
        else:
            raise BackupError("Recovery container did not become ready.")
        # Docker can allocate adjacent ports to unrelated services. The
        # isolated verification database has no corresponding HTTP process.
        yield Instance(container, source, app_port=None), f"postgresql+asyncpg://postgres:{password}@{binding}/{DATABASE}"
    finally:
        _docker("stop", "--time", "5", container, timeout=30)


async def audit_webhook_secrets(session, factor_key):
    # Archives predating V3.4 have no subscription table. Restore validation
    # must never send network requests to any receiver.
    if not await session.scalar(text("SELECT to_regclass('exchange_webhooks') IS NOT NULL")):
        return
    from .webhooks import Subscription, signer

    active = select(Subscription).where(Subscription.sealed.is_not(None))
    for hook in await session.scalars(active):
        try:
            signer(hook, Fernet(factor_key) if factor_key else None)
        except (InvalidToken, ValueError, TypeError):
            raise BackupError("Restore the original venue key to read webhook secrets.") from None


async def audit_restored(url, source, factor_key=None):
    database = create_database(url)
    try:
        async with database.session_factory.begin() as session:
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            _require_venue(await session.scalar(text(VENUE_IDENTITY)), source)
            for factor in await session.scalars(select(Authenticator).where(Authenticator.last_counter.is_not(None))):
                try:
                    if not factor_key or not Fernet(factor_key).decrypt(factor.sealed_seed).startswith(factor.user_id.bytes):
                        raise InvalidToken
                except (ValueError, InvalidToken):
                    raise BackupError("Restore the original authenticator key before activating this backup.") from None
            await audit_webhook_secrets(session, factor_key)
            wallets = list(await session.scalars(select(Wallet)))
            failures = 0
            for wallet in wallets:
                report = await inspect_wallet(session, wallet)
                failures += int(not report["ok"])
            if failures:
                raise BackupError(f"Reconciliation failed for {failures} wallet(s). No activation.")
            return dict(source=source, wallets=len(wallets),
                        entries=await session.scalar(select(func.count()).select_from(Entry)),
                        holdings=await session.scalar(select(func.count()).select_from(Holding)),
                        open_orders_and_positions=await session.scalar(select(func.count()).select_from(Trade).where(
                            Trade.status.in_(("PENDING", "ACTIVE")))))
    finally:
        await database.engine.dispose()


def verify(dump, source, factor_key=None):
    with isolated(source) as (stage, url):
        stage.restore(dump)
        return asyncio.run(audit_restored(url, source, factor_key))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "verify", "apply"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--public", action="store_true")
    args = parser.parse_args()
    box = Fernet(os.environ.pop("PAPER_BACKUP_KEY"))
    factor_key = os.environ.pop("PAPER_TOTP_KEY", None)
    pin_local_docker()
    source = "public" if args.public else "local_synthetic"
    if args.action == "create":
        save(local_instance(args.public), args.file, box)
        print(f"Encrypted {source} backup saved to {args.file}")
        return
    dump = read(args.file, box, source)
    result = verify(dump, source, factor_key)
    print("Isolated restore and reconciliation passed", json.dumps(result))
    if args.action == "apply":
        measurements = {}
        saved = local_instance(args.public).activate(dump, measurements=measurements)
        print(f"Activated verified backup. Previous database retained as {saved}.")
        print("Review gaps and reconcile before enabling execution", json.dumps(measurements))


if __name__ == "__main__":
    try:
        main()
    except BackupError as error:
        raise SystemExit(str(error)) from None
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        raise SystemExit(f"Backup operation failed ({type(error).__name__}). Check the path, local key and Docker.") from None
