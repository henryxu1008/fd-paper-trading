"""Exercise the adjacent release in both directions on one disposable synthetic venue."""
import asyncio
import json
import secrets
import sys
from pathlib import Path
from time import perf_counter
from uuid import uuid4

# Isolated Python workers do not inherit the checkout's import path.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from exchange_resilience import (
    ADJACENT, ADJACENT_SCHEMA, HISTORICAL_SCHEMA, TICK, VENUE, application, elapsed, login, run_probe, unpack_previous,
)

# (phase, number of ledger entries, outstanding orders). A prior-version
# application must be able to cancel an order placed by the candidate.
PHASES = (("seed", 3, 1), ("upgrade", 4, 2), ("rollback", 5, 1), ("reupgrade", 5, 1))
API = "/api/v1/exchange"


async def _downgrade(url, schema):
    from fd_paper_trading.paper_exchange import migrate
    from fd_paper_trading.persistence.base import create_database

    db = create_database(url)
    try:
        async with db.engine.begin() as conn:
            if await migrate.current(conn) != migrate.HEAD:
                raise RuntimeError("Candidate did not reach the current schema")
            await migrate.rehearse(conn, VENUE, schema)
            await migrate.rollback(conn, VENUE, schema)
    finally:
        await db.engine.dispose()


def _checkpoint(sandbox, previous, schema, entries):
    # Check the original journal, including the exact immutable command and
    # execution facts. Counts alone miss a consistent but rewritten ledger.
    raw = sandbox.sql("""
        SELECT json_build_object(
          'revision', (SELECT version_num FROM exchange_schema_version),
          'entries', (SELECT json_agg(json_build_array(user_id, sequence, trade_id, request_id,
                         kind, amount::text, balance::text, fee::text, occurred_at, intent, detail)
                         ORDER BY sequence) FROM exchange_entries),
          'bar', (SELECT json_build_array(source, symbol, timeframe, ts, ohlcv, revision, recorded_at)
                  FROM exchange_candles)
        )
    """)
    snapshot = json.loads(raw)
    if snapshot["revision"] != schema or len(snapshot["entries"]) != entries:
        raise RuntimeError("Unexpected release marker or ledger length")
    if not snapshot["bar"] or snapshot["bar"][-2] != 1 or not snapshot["bar"][-1]:
        raise RuntimeError("Missing archive provenance")
    if previous and (previous["bar"] != snapshot["bar"]
                     or snapshot["entries"][:len(previous["entries"])] != previous["entries"]):
        raise RuntimeError("A release rewrote prior evidence")
    return snapshot


def adjacent_roundtrip(directory, revision=ADJACENT, prior_schema=ADJACENT_SCHEMA):
    from cryptography.fernet import Fernet
    from fd_paper_trading.paper_exchange import migrate
    from fd_paper_trading.paper_exchange.database_backup import isolated

    unpack_previous(directory, revision)
    times = {}
    with isolated(VENUE) as (sandbox, url):
        # Only this new database is passed to the workers. Release credentials
        # and all raw snapshots stay out of the aggregate report.
        setup = dict(url=url, key=Fernet.generate_key().decode(),
                     account=dict(email=f"test-{uuid4().hex}@example.invalid", password=secrets.token_hex(16)),
                     requests=[str(uuid4()) for _ in range(4)])
        previous = None
        for phase, entries, pending in PHASES:
            schema = prior_schema if phase in ("seed", "rollback") else migrate.HEAD
            start = perf_counter()
            if phase == "rollback" and prior_schema != migrate.HEAD:
                asyncio.run(_downgrade(url, prior_schema))
            payload = dict(setup, phase=phase, schema=schema, entries=entries, pending=pending)
            run_probe(__file__, directory, payload, f"Adjacent release {phase}")
            previous = _checkpoint(sandbox, previous, schema, entries)
            times[phase + "_ms"] = elapsed(start)
    return dict(previous=revision, previous_schema=prior_schema, current_schema=migrate.HEAD,
                ledger_checks=len(PHASES), entries=len(previous["entries"]), disposition="verified", **times)


async def _orders(client, phase, requests):
    async def send(index, event, first_phase, **terms):
        if event == "CANCEL":
            path = f"/{terms['trade']}/cancel"
            body = {}
        else:
            path = ""
            body = dict(symbol="BTCUSDT", product="spot", side="BUY", quantity="0.02", quoted_at=TICK, **terms)
        response = await client.post(API + "/orders" + path, json=dict(body, request_id=requests[index]))
        receipt = response.raise_for_status().json()
        if receipt["event"] != event or receipt["replayed"] != (phase != first_phase):
            raise RuntimeError("Release failed to preserve command replay")
        return receipt["id"]

    await send(0, "BUY", "seed", time_in_force="FOK")
    await send(1, "HOLD", "seed", limit_price="100", post_only=True)
    if phase != "seed":
        trade = await send(2, "HOLD", "upgrade", limit_price="110", post_only=True)
        if phase in ("rollback", "reupgrade"):
            await send(3, "CANCEL", "rollback", trade=trade)


async def _check_mobile(client, phase, requests, *, quick_available=True):
    # Verify the original command after the upgrade without sending a POST.
    response = await client.get(API + "/commands/" + requests[0])
    receipt = response.raise_for_status().json()
    result = receipt.get("result") or {}
    if receipt["request_id"] != requests[0] or result.get("event") != "BUY" or result.get("replayed") is not True:
        raise RuntimeError("Could not recover the original receipt")
    expected = dict(revision=1, categories=["risk"], quiet_start=1260, quiet_end=360)
    if phase == "upgrade":
        settings = dict(expected, owner=receipt["owner_id"], revision=0)
        (await client.put(API + "/messages/preferences", json=settings)).raise_for_status()
    wallet = (await client.get(API + "/portfolio")).raise_for_status().json()
    if wallet["user"]["id"] != receipt["owner_id"] or wallet["inbox"]["preferences"] != expected:
        raise RuntimeError("An upgrade lost notification preferences")
    if phase == "rollback" and not quick_available:
        # Legacy binaries ignore the additive table. Re-upgrade must still
        # recover the same ordered shortcuts and compare-and-swap revision.
        return
    url = API + "/mobile/quick"
    quick = dict(owner=receipt["owner_id"], revision=1, symbols=["ETHUSDT", "BTCUSDT"], amounts=["50", "2.5"])
    if phase == "upgrade":
        (await client.put(url, json=dict(quick, revision=0))).raise_for_status()
    if (await client.get(url)).raise_for_status().json() != quick:
        raise RuntimeError("An upgrade lost spot shortcuts")


async def _worker(phase, url, key, account, requests, schema, entries, pending):
    # Import the application only after selecting its source tree, before
    # init_db can bootstrap a previously empty store or migrate an older one.
    prior = phase in ("seed", "rollback")
    root = (Path.cwd() if prior else Path(__file__).resolve().parents[1]) / "src"
    sys.path.insert(0, str(root))
    from fd_paper_trading.paper_exchange import database_backup, migrate

    if not Path(migrate.__file__).resolve().is_relative_to(root.resolve()) or migrate.HEAD != schema:
        raise RuntimeError("Unexpected release source or migration head")
    async with application(url, lifespan=True, factor=key.encode()) as (state, client):
        if not state.exchange_runtime.leader or (await client.get("/health")).json()["quotes"] != VENUE:
            raise RuntimeError("Synthetic release failed to start")
        if phase == "seed":
            (await client.post("/api/v1/auth/register", json=account)).raise_for_status()
        client.headers.update(await login(client, account))
        await _orders(client, phase, requests)
        if not prior or (phase == "rollback" and schema != HISTORICAL_SCHEMA):
            await _check_mobile(client, phase, requests,
                                quick_available="venue_84_mobile" in getattr(migrate, "REVISIONS", ()))
        params = dict(symbol="BTCUSDT", timeframe="1d", start="2025-01-02", end="2025-01-02",
                      cached_only=phase != "seed")
        history = (await client.get(API + "/archive", params=params)).raise_for_status().json()
        if history["missing"] or history["added"] != int(phase == "seed") or history["revision"] != 1:
            raise RuntimeError("Archive was not readable across releases")
    # Full ledger replay on this release's own implementation. This also checks
    # the reserved balance and whether the candidate's hold was released once.
    actual = await database_backup.audit_restored(url, VENUE, key.encode())
    if actual != dict(source=VENUE, wallets=1, entries=entries, holdings=1, open_orders_and_positions=pending):
        raise RuntimeError("Adjacent release reconciliation changed the expected inventory")


if __name__ == "__main__":
    asyncio.run(_worker(**json.load(sys.stdin)))
