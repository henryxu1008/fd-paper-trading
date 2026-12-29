"""Account-synced spot shortcuts never cross the order or settlement boundary."""

import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate
from test_exchange_security import SEC, api_token, login
from test_paper_exchange import BASE, order, submit, user, venue

URL = BASE + "/mobile/quick"
DEFAULTS = dict(revision=0, symbols=[], amounts=["50", "100", "250"])


async def read(v, auth=None):
    response = await v.client.get(URL, headers=auth or v.auth)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    return response.json()


async def test_spot_shortcuts_sync_across_sessions_without_touching_a_wallet(venue):
    v = venue
    initial = await read(v)
    owner = str(UUID(initial["owner"]))
    assert initial == dict(DEFAULTS, owner=owner)
    async with v.app.state.db.engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM exchange_mobile_quick")) == 0
        email = await conn.scalar(text("SELECT email FROM users WHERE id=:owner"), dict(owner=UUID(owner)))
    other_device = await login(v, email)
    choices = ["ETHUSDT", "BTCUSDT", "USDJPY", "XAGUSD", "XAUUSD", "SOLUSDT"]
    draft = dict(initial, symbols=choices, amounts=["250.00", "2.00", "999999999.99", "2.50"])
    response = await v.client.put(URL, json=draft, headers=v.auth)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    saved = dict(draft, revision=1, amounts=["250", "2", "999999999.99", "2.5"])
    assert response.json() == await read(v, other_device) == saved
    async with v.app.state.db.engine.connect() as conn:
        for table in ("exchange_notification_preferences", "exchange_wallets", "exchange_trades",
                      "exchange_entries", "exchange_messages"):
            assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0


async def test_shortcuts_never_run_lazy_settlement_on_existing_wallet(venue):
    v = venue
    await submit(v, order(product="options", side="PUT", duration=60, quantity="1"))
    v.clock.advance(120)
    draft = dict(await read(v), symbols=["BTCUSDT"])
    assert (await v.client.put(URL, json=draft, headers=v.auth)).status_code == 200
    expired = text("SELECT count(*) FROM exchange_entries WHERE kind='EXPIRED'")
    async with v.app.state.db.engine.connect() as conn:
        assert await conn.scalar(expired) == 0
    await v.app.state.exchange_sweeper.sweep()
    async with v.app.state.db.engine.connect() as conn:
        assert await conn.scalar(expired) == 1


async def test_spot_shortcuts_first_and_later_edits_are_compare_and_swap(venue):
    v = venue
    current = await read(v)
    for revision in (0, 1):
        requests = [v.client.put(URL, headers=v.auth, json=dict(current, symbols=[symbol]))
                    for symbol in ("BTCUSDT", "ETHUSDT")]
        winner, loser = sorted(await asyncio.gather(*requests), key=lambda r: r.status_code)
        assert winner.status_code == 200 and loser.status_code == 409
        assert loser.json()["error"]["code"] == "preferences_changed"
        current = await read(v)
        assert current == winner.json() and current["revision"] == revision + 1


async def test_spot_shortcuts_require_current_interactive_owner(venue):
    v = venue
    draft = dict(await read(v), symbols=["BTCUSDT"])
    other = await user(v.client)
    foreign = await read(v, other)
    assert foreign["owner"] != draft["owner"]
    response = await v.client.put(URL, json=draft, headers=other)
    assert response.status_code == 409 and response.json()["error"]["code"] == "account_changed"
    assert await read(v, other) == foreign
    assert (await v.client.put(URL, json=draft, headers=v.auth)).status_code == 200
    assert await read(v, other) == foreign
    token = await api_token(v, v.auth)
    assert (await v.client.post(SEC + "/logout", headers=v.auth)).status_code == 204
    for auth, code in ((None, 401), (token, 403), (v.auth, 401)):
        assert (await v.client.get(URL, headers=auth)).status_code == code
        assert (await v.client.put(URL, json=draft, headers=auth)).status_code == code


async def test_spot_shortcuts_reject_invalid_budgets_pairs_and_execution_fields(venue):
    v = venue
    initial = await read(v)
    draft = dict(initial, symbols=["BTCUSDT"])
    for change in (
        dict(symbols=[]), dict(symbols=["XAUUSD"] * 2), dict(symbols=["UNKNOWN"]), dict(symbols=["btcusdt"]),
        dict(symbols=["BTCUSDT", "ETHUSDT", "SOLUSDT", "XAUUSD", "XAGUSD", "EURUSD", "USDJPY"]),
        dict(amounts=[]), dict(amounts=["50.0", "50"]), dict(amounts=["2", "3", "4", "5", "6"]),
        *(dict(amounts=[value]) for value in (10, True, None, "0", "1.99", "-2", "02", "1000000000",
                                              "2.001", "2e1", " 2", "+2", "2.", "NaN", "Infinity")),
        dict(revision=-1), dict(revision=True), dict(revision=2**53), dict(owner=None),
        dict(side="SELL"), dict(auto_submit=True), dict(credentials={}),
    ):
        response = await v.client.put(URL, json=draft | change, headers=v.auth)
        assert response.status_code == 422, (change, response.text)
    assert await read(v) == initial


async def test_previous_application_upgrade_installs_and_checks_shortcut_storage(venue):
    db = venue.app.state.db
    async with db.engine.connect() as conn:
        await conn.execute(text("DROP TABLE exchange_mobile_quick"))
        with pytest.raises(RuntimeError, match="Missing venue infrastructure"):
            await migrate.migrate(conn, db.exchange_source)
        await migrate.migrate(conn, db.exchange_source, "venue_833_integrity")
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT count(*) FROM exchange_mobile_quick")) == 0
