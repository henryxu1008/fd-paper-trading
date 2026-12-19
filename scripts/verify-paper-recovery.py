"""Exercise backup, recovery and non-destructive cutover using disposable containers only."""

import asyncio
import secrets
import socket
import tempfile
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text

from fd_paper_trading.api.app import create_app
from fd_paper_trading.paper_exchange.access import Recovery
from fd_paper_trading.paper_exchange.authenticator import Authenticator
from fd_paper_trading.paper_exchange.database_backup import (
    BackupError, audit_restored, isolated, pin_local_docker, read, save, verify,
)
from fd_paper_trading.persistence.base import create_database, init_db
from fd_paper_trading.persistence.models import ApiToken

VENUE = "local_synthetic"


async def seed(url, factor_key):
    app = create_app(database_url=url, paper_only=True, paper_exchange=True)
    app.state.exchange_factor_key = factor_key
    app.state.exchange_clock = lambda: 1797840082  # An exact synthetic tick.
    await init_db(app.state.db)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            account = dict(email=f"test-{uuid4().hex}@example.invalid", password=secrets.token_hex(16))
            (await c.post("/api/v1/auth/register", json=account)).raise_for_status()
            response = await c.post("/api/v1/auth/login", json=account)
            c.headers["Authorization"] = "Bearer " + response.json()["access_token"]
            now = app.state.exchange_clock()
            for fields in [dict(time_in_force="FOK"), dict(limit_price="100", post_only=True)]:
                body = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02",
                            quoted_at=now, request_id=str(uuid4()), **fields)
                (await c.post("/api/v1/exchange/orders", json=body)).raise_for_status()
            report = (await c.post("/api/v1/exchange/accounting/reconcile")).json()
            assert report["ok"] and report["sequence"] == 3
            (await c.post("/api/v1/exchange/developer/keys", json={
                "name": "recovery-drill", "scope": "read", "days": 7, "request_id": str(uuid4()),
                "password": account["password"],
            })).raise_for_status()
            (await c.post("/api/v1/exchange/developer/webhooks", json={
                "url": "http://127.0.0.1:39481/webhook", "request_id": str(uuid4()),
                "password": account["password"],
            })).raise_for_status()
            uid = UUID((await c.get("/api/v1/exchange/portfolio")).json()["user"]["id"])
            async with app.state.db.session_factory.begin() as session:
                session.add(ApiToken(user_id=uid, token_hash=secrets.token_hex(32)))
                session.add(Recovery(user_id=uid, digest=secrets.token_hex(32)))
                sealed = Fernet(factor_key).encrypt(uid.bytes + secrets.token_bytes(20))
                session.add(Authenticator(user_id=uid, sealed_seed=sealed, last_counter=1,
                                          backup_digests=[secrets.token_hex(32)]))
    finally:
        await app.state.exchange_lab.close()
        await app.state.db.engine.dispose()


def must_reject(operation):
    try:
        operation()
    except BackupError:
        return
    raise AssertionError("Unverified archive was accepted")


async def check_offline_guards(sandbox, url):
    sandbox.require_offline()
    assert sandbox.app_port is None
    with socket.create_server(("127.0.0.1", 0)) as app:
        attached = replace(sandbox, app_port=app.getsockname()[1])
        must_reject(attached.require_offline)
    db = create_database(url)
    try:
        async with db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            must_reject(sandbox.require_offline)
    finally:
        await db.engine.dispose()


def drill(directory):
    pin_local_docker()
    box = Fernet(Fernet.generate_key())
    factor_key = Fernet.generate_key()
    file = directory / "recovery.fdbackup"
    with isolated(VENUE) as (sandbox, url):
        asyncio.run(seed(url, factor_key))
        asyncio.run(check_offline_guards(sandbox, url))
        save(sandbox, file, box)
        must_reject(lambda: read(file, box, "public"))
        must_reject(lambda: read(file, Fernet(Fernet.generate_key()), VENUE))
        damaged = directory / "damaged.fdbackup"
        damaged.write_bytes(file.read_bytes()[:-24])
        must_reject(lambda: read(damaged, box, VENUE))
        dump = read(file, box, VENUE)
        must_reject(lambda: asyncio.run(audit_restored(url, VENUE, Fernet.generate_key())))
        expected = verify(dump, VENUE, factor_key)
        assert expected == dict(source=VENUE, entries=3, wallets=1, holdings=1, open_orders_and_positions=1)

        # Deliberate inconsistency only inside this generated, ephemeral test instance.
        sandbox.sql("UPDATE exchange_wallets SET available = available + 1")
        damaged_db = directory / "bad-balance.fdbackup"
        save(sandbox, damaged_db, box)
        must_reject(lambda: verify(read(damaged_db, box, VENUE), VENUE, factor_key))
        old_cash = sandbox.sql("SELECT available FROM exchange_wallets")
        saved = sandbox.activate(dump)
        assert sandbox.sql("SELECT available FROM exchange_wallets", saved) == old_cash
        assert sandbox.sql("SELECT available FROM exchange_wallets") != old_cash
        assert sandbox.sql("SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL", saved) == "1"
        assert sandbox.sql("SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL") == "0"
        for query in ("SELECT count(*) FROM exchange_developer_keys WHERE revoked_at IS NULL",
                      "SELECT count(*) FROM exchange_webhooks WHERE sealed IS NOT NULL"):
            assert sandbox.sql(query, saved) == "1"
            assert sandbox.sql(query) == "0"
        assert sandbox.sql("SELECT count(*) FROM exchange_sessions") == "0"
        assert sandbox.sql("SELECT count(*) FROM exchange_recovery") == "0"
        assert sandbox.sql("SELECT cardinality(backup_digests) FROM exchange_authenticators") == "0"
        assert asyncio.run(audit_restored(url, VENUE, factor_key)) == expected
        print("Recovery drill passed. Verified balances, holdings, orders and the retained database.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        drill(Path(tmp))
