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
    HISTORICAL_SCHEMA, TICK, VENUE, application, archived_revision, elapsed,
    login, run_probe, unpack_previous,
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


def quick_revisions(prior_schema):
    from fd_paper_trading.paper_exchange.venue_revisions import REVISIONS

    # Zero marks a legacy phase with no shortcut API.
    return [1, 2, 3, 3] if REVISIONS.index(prior_schema) >= REVISIONS.index("venue_84_mobile") else [0, 1, 0, 1]


def adjacent_roundtrip(directory, revision, prior_schema, candidate, release):
    from cryptography.fernet import Fernet
    from fd_paper_trading.paper_exchange import migrate
    from fd_paper_trading.paper_exchange.database_backup import isolated

    if release == revision:
        raise RuntimeError("Release comparison requires distinct sources")
    unpack_previous(directory, revision)
    times = {}
    sources, revisions = [], []
    expected = quick_revisions(prior_schema)
    with isolated(VENUE) as (sandbox, url):
        # Only this new database is passed to the workers. Release credentials
        # and all raw snapshots stay out of the aggregate report.
        setup = dict(url=url, key=Fernet.generate_key().decode(),
                     account=dict(email=f"test-{uuid4().hex}@example.invalid", password=secrets.token_hex(16)),
                     requests=[str(uuid4()) for _ in range(4)])
        previous = None
        for phase, entries, pending in PHASES:
            prior = phase in ("seed", "rollback")
            schema = prior_schema if prior else migrate.HEAD
            start = perf_counter()
            if phase == "rollback" and prior_schema != migrate.HEAD:
                asyncio.run(_downgrade(url, prior_schema))
            payload = dict(setup, phase=phase, schema=schema, entries=entries, pending=pending,
                           previous_quick=bool(expected[0]))
            output = run_probe(__file__, directory if prior else candidate, payload, f"Adjacent release {phase}")
            # Read back the real worker identity, including on unchanged schemas.
            observed = json.loads(output.splitlines()[-1])
            if observed["phase"] != phase or observed["revision"] != (revision if prior else release):
                raise RuntimeError("Unexpected release worker")
            sources.append(observed["revision"])
            revisions.append(observed["quick_revision"])
            previous = _checkpoint(sandbox, previous, schema, entries)
            times[phase + "_ms"] = elapsed(start)
    if revisions != expected:
        raise RuntimeError("Unexpected shortcut revisions")
    return dict(previous=revision, previous_schema=prior_schema, current_schema=migrate.HEAD,
                source_revisions=sources, quick_revisions=revisions,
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


async def _check_mobile(client, phase, requests, *, previous_quick=False):
    # Verify the original command after the upgrade without sending a POST.
    response = await client.get(API + "/commands/" + requests[0])
    receipt = response.raise_for_status().json()
    result = receipt.get("result") or {}
    if receipt["request_id"] != requests[0] or result.get("event") != "BUY" or result.get("replayed") is not True:
        raise RuntimeError("Could not recover the original receipt")
    owner = receipt["owner_id"]
    if phase != "seed":
        expected = dict(revision=1, categories=["risk"], quiet_start=1260, quiet_end=360)
        if phase == "upgrade":
            settings = dict(expected, owner=owner, revision=0)
            (await client.put(API + "/messages/preferences", json=settings)).raise_for_status()
        wallet = (await client.get(API + "/portfolio")).raise_for_status().json()
        if wallet["user"]["id"] != owner or wallet["inbox"]["preferences"] != expected:
            raise RuntimeError("An upgrade lost notification preferences")

    if not previous_quick and phase in ("seed", "rollback"):
        return 0
    url = API + "/mobile/quick"
    states = [
        dict(owner=owner, revision=0, symbols=[], amounts=["50", "100", "250"]),
        dict(owner=owner, revision=1, symbols=["ETHUSDT", "BTCUSDT"], amounts=["50", "2.5"]),
        dict(owner=owner, revision=2, symbols=["BTCUSDT", "ETHUSDT"], amounts=["75", "100"]),
        dict(owner=owner, revision=3, symbols=["SOLUSDT"], amounts=["200", "50"]),
    ]
    # Read before writing. Both releases must preserve order and reject
    # stale cross-device edits even if a migration was never necessary.
    current = ({"seed": 0, "upgrade": 1, "rollback": 2, "reupgrade": 3}[phase]
               if previous_quick else int(phase == "reupgrade"))
    if (await client.get(url)).raise_for_status().json() != states[current]:
        raise RuntimeError("An upgrade lost spot shortcuts")
    if phase != "reupgrade":
        draft = dict(states[current + 1], revision=current)
        (await client.put(url, json=draft)).raise_for_status()
        current += 1
    stale = await client.put(url, json=dict(states[1], revision=current - 1))
    if stale.status_code != 409 or stale.json()["error"]["code"] != "preferences_changed":
        raise RuntimeError("Stale shortcuts accepted across releases")
    actual = (await client.get(url)).raise_for_status().json()
    if actual != states[current]:
        raise RuntimeError("A release changed spot shortcuts")
    return actual["revision"]


async def _worker(phase, url, key, account, requests, schema, entries, pending, previous_quick):
    # Import the application only after selecting its source tree, before
    # init_db can bootstrap a previously empty store or migrate an older one.
    prior = phase in ("seed", "rollback")
    revision = archived_revision(Path.cwd())
    root = Path.cwd() / "src"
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
        quick = 0
        if not prior or previous_quick or (phase == "rollback" and schema != HISTORICAL_SCHEMA):
            quick = await _check_mobile(client, phase, requests, previous_quick=previous_quick)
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
    for name, module in tuple(sys.modules.items()):
        if not name.startswith("fd_paper_trading."):
            continue
        file = getattr(module, "__file__", None)
        if file and not Path(file).resolve().is_relative_to(root):
            raise RuntimeError("Mixed release sources")
    return dict(phase=phase, revision=revision, quick_revision=quick)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(_worker(**json.load(sys.stdin)))))
