"""Exercise real row locks and the HTTP boundary using a disposable local PostgreSQL."""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from fd_paper_trading.api.app import create_app
from fd_paper_trading.paper_exchange.catalogue import DAY, PAIRS
from fd_paper_trading.paper_exchange.rules import cash, spot_cost
from fd_paper_trading.paper_exchange.market import first_crossing, price_at, quote_at
from fd_paper_trading.persistence.base import init_db

MONDAY = int(datetime(2026, 12, 21, tzinfo=UTC).timestamp())
NOW = MONDAY + 38_482
BTC = PAIRS["BTCUSDT"]
BASE = "/api/v1/exchange"


def test_exchange_cannot_attach_to_general_service_or_wrong_store():
    with pytest.raises(ValueError, match="paper-only"):
        create_app(database_url="sqlite+aiosqlite://", paper_exchange=True)
    with pytest.raises(ValueError, match="dedicated"):
        create_app(database_url="sqlite+aiosqlite://", paper_exchange=True, paper_only=True)
    classic = create_app(database_url="sqlite+aiosqlite://", paper_only=True)
    assert not any(BASE in path for path in classic.openapi()["paths"])


async def test_local_tables_do_not_leak_to_a_subsequent_general_database():
    from sqlalchemy import inspect

    from fd_paper_trading.persistence.base import Base, ExchangeBase, LocalExerciseBase

    url = "postgresql+asyncpg://postgres@127.0.0.1:5432/paper_trading_local"
    venue = create_app(database_url=url, paper_exchange=True, paper_only=True)
    classic = create_app(database_url=url, paper_only=True)
    other = create_app(database_url="sqlite+aiosqlite://", paper_only=True)
    try:
        assert venue.state.db.local_schemas == (LocalExerciseBase.metadata, ExchangeBase.metadata)
        assert classic.state.db.local_schemas == (LocalExerciseBase.metadata,)
        assert set(ExchangeBase.metadata.tables) == {
            "exchange_wallets", "exchange_holdings", "exchange_trades", "exchange_entries", "exchange_following",
        }
        assert len(LocalExerciseBase.metadata.tables) == 6
        assert not set(Base.metadata.tables) & set(ExchangeBase.metadata.tables)
        assert not set(Base.metadata.tables) & set(LocalExerciseBase.metadata.tables)
        await init_db(other.state.db)
        async with other.state.db.engine.connect() as conn:
            tables = await conn.run_sync(lambda db: inspect(db).get_table_names())
        assert set(tables) == set(Base.metadata.tables)
    finally:
        for app in (venue, classic, other):
            await app.state.db.engine.dispose()


async def user(client):
    identity = {"email": f"test-{uuid4().hex}@example.invalid", "password": "local-practice-123"}
    assert (await client.post("/api/v1/auth/register", json=identity)).status_code == 201
    login = (await client.post("/api/v1/auth/login", json=identity)).json()
    return {"Authorization": f"Bearer {login['access_token']}"}


@pytest.fixture
async def venue():
    url = os.environ.get("FD_EXCHANGE_TEST_URL")
    if not url:
        pytest.skip("Run scripts/test-paper-exchange.ps1 for the dedicated PostgreSQL tests")
    app = create_app(database_url=url, paper_exchange=True, paper_only=True)
    clock = SimpleNamespace(now=NOW)
    app.state.exchange_clock = lambda: clock.now
    await init_db(app.state.db)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield SimpleNamespace(client=client, auth=await user(client), clock=clock, app=app)
    finally:
        await app.state.db.engine.dispose()


def order(**params):
    return {
        "request_id": str(uuid4()), "product": "spot", "side": "BUY", "symbol": BTC.symbol,
        "quantity": "0.01", "quoted_at": NOW, **params,
    }


async def submit(v, payload, suffix="", status=200, auth=None):
    r = await v.client.post(BASE + "/orders" + suffix, headers=auth or v.auth, json=payload)
    assert r.status_code == status, r.text
    return r.json()


async def wallet(v, auth=None):
    r = await v.client.get(BASE + "/portfolio", headers=auth or v.auth)
    assert r.status_code == 200, r.text
    data = r.json()
    entries = data["history"]["entries"]
    balance = sum(Decimal(row["amount"]) for row in entries)
    assert balance == Decimal(data["available"]) == Decimal(entries[0]["balance"]) >= 0
    assert sum(Decimal(data[key]) for key in ("spot", "futures", "options", "reserved", "available")) == Decimal(data["equity"])
    return data


async def test_demo_leaders_are_ranked_on_completed_bars_and_follow_is_private(venue):
    v = venue
    response = await v.client.get(BASE + "/leaders")
    assert response.status_code == 200
    board = response.json()
    assert board["end"] <= NOW < board["end"] + board["interval"]
    assert board["end"] - board["start"] == 21 * DAY
    ranked = board["leaders"]
    assert len(ranked) == len({row["id"] for row in ranked}) == 6
    assert ranked == sorted(ranked, key=lambda row: (-row["return_pct"], row["id"]))
    for row in ranked:
        assert len(row["equity"]) == 127
        assert row["equity"][0] == 10000
        assert row["return_pct"] == pytest.approx((row["equity"][-1] / 10000 - 1) * 100, abs=.000051)
        assert row["trades"] >= 0 and 0 <= row["drawdown_pct"] <= 100
    v.clock.now = board["end"] + board["interval"] - 2
    assert (await v.client.get(BASE + "/leaders")).json() == board
    v.clock.now += 2
    assert (await v.client.get(BASE + "/leaders")).json()["end"] == v.clock.now

    path = BASE + "/following"
    leader = ranked[0]["id"]
    follow = path + "/" + leader
    assert (await v.client.get(path)).status_code == 401
    assert (await v.client.put(follow, json={"enabled": True})).status_code == 401
    assert (await v.client.put(path + "/unknown", headers=v.auth, json={"enabled": True})).status_code == 404
    assert (await v.client.put(follow, headers=v.auth, json={"enabled": True, "amount": 10})).status_code == 422
    initial = await wallet(v)
    responses = await asyncio.gather(*(v.client.put(follow, headers=v.auth, json={"enabled": True}) for _ in range(3)))
    assert all(r.status_code == 200 for r in responses)
    assert (await v.client.get(path, headers=v.auth)).json() == [leader]
    assert (await v.client.get(path, headers=await user(v.client))).json() == []
    for _ in range(2):
        assert (await v.client.put(follow, headers=v.auth, json={"enabled": False})).status_code == 200
    assert (await v.client.get(path, headers=v.auth)).json() == []
    assert await wallet(v) == initial


async def test_public_markets_strict_intents_and_paper_only_routes(venue):
    v = venue
    page = (await v.client.get(BASE + "/markets?symbol=BTCUSDT&timeframe=4h")).json()
    assert page["time"] == NOW and len(page["markets"]) == 27
    assert page["detail"]["candles"][-1]["close"] == str(price_at(BTC, NOW))
    assert (await v.client.get(BASE + "/markets?symbol=NONSENSE")).status_code == 404
    assert (await v.client.get(BASE + "/portfolio")).status_code == 401
    assert (await v.client.post(BASE + "/orders", json=order())).status_code == 401
    for extra in [{"execution_mode": "live"}, {"price": "1"}, {"quantity": "NaN"},
                  {"product": "options", "side": "BUY"}, {"quantity": "0.0000001"}]:
        await submit(v, order(**extra), status=422)
    await submit(v, order(limit_price="20000.001"), status=400)
    await submit(v, order(quoted_at=NOW - 40), status=409)
    await submit(v, order(quoted_at=NOW + 2), status=409)
    assert Decimal((await wallet(v))["available"]) == 10_000


async def test_concurrent_grant_idempotency_balance_and_conflict(venue):
    v = venue
    intent = order(quantity="0.15")
    results = await asyncio.gather(*(submit(v, intent) for _ in range(5)))
    assert len({r["id"] for r in results}) == 1
    assert sum(not r["replayed"] for r in results) == 1
    await submit(v, {**intent, "side": "SELL"}, status=409)
    data = await wallet(v)
    assert len(data["history"]["entries"]) == 2
    assert Decimal(data["holdings"][0]["quantity"]) == Decimal(".15")
    assert Decimal(data["history"]["entries"][0]["price"]) == quote_at(BTC, NOW).ask
    results = await asyncio.gather(*(v.client.post(
        BASE + "/orders", json=order(quantity="0.04"), headers=v.auth,
    ) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [200, 400]
    v.clock.now += 60
    assert (await submit(v, intent))["replayed"]
    assert Decimal((await wallet(v))["holdings"][0]["quantity"]) == Decimal(".19")


async def test_limit_freeze_inventory_cancel_replay_and_owner_isolation(venue):
    v = venue
    other = await user(v.client)
    pending = await submit(v, order(limit_price="12000"))
    data = await wallet(v)
    assert Decimal(data["reserved"]) == Decimal("120.12")
    assert Decimal(data["equity"]) == 10000
    cancel = {"request_id": str(uuid4())}
    suffix = f"/{pending['id']}/cancel"
    await submit(v, cancel, suffix, auth=other, status=404)
    assert Decimal((await wallet(v, other))["available"]) == 10000
    assert (await submit(v, cancel, suffix))["event"] == "CANCEL"
    assert (await submit(v, cancel, suffix))["replayed"]
    assert Decimal((await wallet(v))["available"]) == 10000
    await submit(v, order())
    sell = await submit(v, order(side="SELL", limit_price="99999"))
    assert Decimal((await wallet(v))["holdings"][0]["available"]) == 0
    await submit(v, order(side="SELL"), status=400)
    await submit(v, {"request_id": str(uuid4())}, f"/{sell['id']}/cancel")
    await submit(v, order(side="SELL"))
    after = await wallet(v)
    assert after["holdings"] == [] and after["active"] == []
    assert Decimal(after["history"]["entries"][0]["realized_pnl"]) == Decimal(after["available"]) - 10000


async def test_crossing_limits_use_execution_notional_and_do_not_consume_a_resting_slot(venue, monkeypatch):
    from fd_paper_trading.paper_exchange import service

    v = venue
    quote = quote_at(BTC, NOW)
    # A very high cap must not turn a sub-minimum instant fill into an eligible purchase.
    tiny = await submit(v, order(quantity="0.000001", limit_price="2000000"), status=400)
    assert tiny["error"]["code"] == "minimum_order"
    assert len((await wallet(v))["history"]["entries"]) == 1
    monkeypatch.setattr(service, "MAX_ACTIVE", 1)
    pending = await submit(v, order(limit_price="20000"))
    blocked = await submit(v, order(limit_price="20000"), status=409)
    assert blocked["error"]["code"] == "too_many_active"
    assert (await submit(v, order(limit_price="2000000")))["event"] == "BUY"
    assert (await submit(v, order(side="SELL", limit_price="10")))["event"] == "SELL"
    after = await wallet(v)
    assert [row["id"] for row in after["active"]] == [pending["id"]]
    sold, bought, held, grant = after["history"]["entries"]
    assert Decimal(bought["price"]) == quote.ask and Decimal(bought["limit_price"]) == 2000000
    assert Decimal(sold["price"]) == quote.bid and Decimal(sold["limit_price"]) == 10
    assert Decimal(held["amount"]) == -Decimal("200.2")
    assert Decimal(after["equity"]) - Decimal(grant["balance"]) == Decimal(sold["realized_pnl"])


async def test_worker_fills_limits_at_first_crossing_not_later_poll(venue):
    v = venue
    edge = price_at(BTC, NOW) - 50
    limit = edge + BTC.price(BTC.spread_ticks)
    pending = await submit(v, order(limit_price=str(limit)))
    v.clock.now = NOW + 3600
    hit = first_crossing(BTC, NOW, v.clock.now, edge, below=True)
    assert hit is not None and quote_at(BTC, v.clock.now).ask > limit
    await v.app.state.exchange_sweeper.sweep()
    await v.app.state.exchange_sweeper.sweep()
    data = await wallet(v)
    assert not data["active"] and Decimal(data["reserved"]) == 0
    event = data["history"]["entries"][0]
    assert event["id"] == pending["id"] and event["time"] == hit
    assert Decimal(event["price"]) == quote_at(BTC, hit).ask <= limit
    assert len(data["history"]["entries"]) == 3


async def test_isolated_long_short_close_and_liquidation(venue):
    v = venue
    preview = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()["detail"]["liquidation"]
    assert preview["LONG"]["1"] is None
    long = await submit(v, order(product="futures", side="LONG", leverage=5))
    await submit(v, order(product="futures", side="SHORT", leverage=100))
    active = (await wallet(v))["active"]
    assert len(active) == 2
    for row in active:
        assert Decimal(row["liquidation_price"]) == Decimal(preview[row["side"]][str(row["leverage"])])
    close = {"request_id": str(uuid4()), "quoted_at": NOW}
    route = f"/{long['id']}/close"
    assert (await submit(v, close, route))["event"] == "CLOSED"
    assert (await submit(v, close, route))["replayed"]
    await submit(v, {**close, "request_id": str(uuid4())}, route, status=409)
    before = await wallet(v)
    v.clock.now = NOW + DAY
    await v.app.state.exchange_sweeper.sweep()
    after = await wallet(v)
    assert not after["active"] and after["history"]["entries"][0]["kind"] == "LIQUIDATED"
    assert Decimal(after["available"]) >= Decimal(before["available"])
    assert Decimal(after["available"]) < 10_000


async def test_expiry_uses_exact_expiry_tick_and_shared_wallet(venue):
    v = venue
    await submit(v, order(product="options", side="PUT", duration=60, quantity="1"))
    await submit(v, order(product="options", side="CALL", duration=60, offset_ticks=10, quantity="1"))
    opened = await wallet(v)
    assert len(opened["active"]) == 2 and Decimal(opened["available"]) < 10000
    v.clock.now = NOW + 86400
    final = await wallet(v)
    assert not final["active"]
    expiry = final["history"]["entries"][:2]
    assert all(r["kind"] == "EXPIRED" and r["time"] == NOW + 60 for r in expiry)
    assert all(Decimal(r["price"]) == price_at(BTC, NOW + 60) for r in expiry)
    assert sum(Decimal(r["amount"]) for r in expiry) == price_at(BTC, NOW) - price_at(BTC, NOW + 60)
    assert (await wallet(v))["available"] == final["available"]


async def test_restart_settles_at_expiry_before_any_account_request(venue):
    """Portfolio reads also run matching, so inspect the database before making one."""
    from sqlalchemy import select

    from fd_paper_trading.paper_exchange.models import Entry, Trade

    v = venue
    command = order(product="options", side="CALL", duration=60, quantity="0.02")
    async with v.app.router.lifespan_context(v.app):
        trade_id = UUID((await submit(v, command))["id"])
    await v.app.state.db.engine.dispose()

    restarted = create_app(
        database_url=os.environ["FD_EXCHANGE_TEST_URL"], paper_exchange=True, paper_only=True,
    )
    restarted.state.exchange_clock = lambda: NOW + 120
    try:
        await init_db(restarted.state.db)
        async with restarted.router.lifespan_context(restarted):
            async with asyncio.timeout(10):
                while True:
                    async with restarted.state.db.session_factory() as session:
                        trade = await session.get(Trade, trade_id)
                        assert trade is not None
                        if trade.status == "EXPIRED":
                            assert trade.finished_at == NOW + 60
                            assert trade.exit_price == price_at(BTC, NOW + 60)
                            break
                    await asyncio.sleep(0.05)
            # Re-scanning an already recovered wallet must not create another cash movement.
            await restarted.state.exchange_sweeper.sweep()
            async with restarted.state.db.session_factory() as session:
                events = (await session.scalars(
                    select(Entry).where(Entry.trade_id == trade_id).order_by(Entry.sequence)
                )).all()
                assert [(e.kind, e.occurred_at) for e in events] == [("PREMIUM", NOW), ("EXPIRED", NOW + 60)]
                assert sum(e.amount for e in events) == trade.realized_pnl
    finally:
        await restarted.state.db.engine.dispose()


async def test_break_allows_only_reductions_and_crypto(venue):
    v = venue
    v.clock.now = MONDAY + DAY * 5 - 30
    gold = order(symbol="XAUUSD", quoted_at=v.clock.now)
    await submit(v, gold)
    await submit(v, order(symbol="XAUUSD", quoted_at=v.clock.now, product="options", side="PUT", duration=60), status=409)
    v.clock.now += 60
    await submit(v, order(symbol="XAUUSD", quoted_at=v.clock.now), status=409)
    await submit(v, order(symbol="XAUUSD", quoted_at=v.clock.now, side="SELL"))
    await submit(v, order(quoted_at=v.clock.now))
    assert [h["symbol"] for h in (await wallet(v))["holdings"]] == [BTC.symbol]


@pytest.mark.parametrize("symbol,quantity,tranche", [
    ("DOGEUSDT", "123456.123457", "7654.321098"),
    ("USDJPY", "5678.123456", "123.111111"),
])
async def test_rounded_quote_averages_cannot_leak_cost_on_partial_sales(venue, symbol, quantity, tranche):
    v = venue
    pair = PAIRS[symbol]
    total = Decimal(quantity)
    await submit(v, order(symbol=symbol, quantity=quantity))
    bought = await wallet(v)
    cost, _ = spot_cost(pair, quote_at(pair, NOW).ask, total, True)
    assert Decimal(bought["holdings"][0]["cost_basis"]) == cost
    first = Decimal(tranche)
    for size in [first, first, total - first * 2]:
        v.clock.now += 120
        await submit(v, order(symbol=symbol, quantity=str(size), side="SELL", quoted_at=v.clock.now))
        state = await wallet(v)
        pnl = sum(Decimal(r["realized_pnl"]) for r in state["history"]["entries"] if r["kind"] == "SELL")
        basis = sum(Decimal(h["cost_basis"]) for h in state["holdings"])
        assert Decimal(state["available"]) + basis == 10_000 + pnl
    assert not state["holdings"]


async def test_contract_ledger_separates_fees_and_preserves_open_event(venue):
    v = venue
    cmd = order(product="futures", side="SHORT", leverage=10, quantity="0.015")
    result = await submit(v, cmd)
    state = await wallet(v)
    opened = state["history"]["entries"][0]
    assert opened["request_id"] == cmd["request_id"]
    assert opened["collateral"] == state["active"][0]["collateral"]
    assert opened["created_at"] == opened["time"] == NOW
    assert Decimal(opened["fee"]) == cash(Decimal(opened["price"]) * Decimal(".015") * Decimal(".0004"), debit=True)
    assert -Decimal(opened["amount"]) == Decimal(opened["fee"]) + Decimal(state["active"][0]["collateral"])
    v.clock.now += 10
    await submit(v, {"request_id": str(uuid4()), "quoted_at": v.clock.now}, f"/{result['id']}/close")
    closed, previous, grant = (await wallet(v))["history"]["entries"]
    assert previous == opened
    assert closed["entry_price"] == opened["price"]
    assert closed["id"] == opened["id"] and closed["request_id"] != opened["request_id"]
    assert Decimal(closed["fee"]) == cash(Decimal(closed["price"]) * Decimal(".015") * Decimal(".0004"), debit=True)
    assert Decimal(closed["balance"]) - Decimal(grant["balance"]) == Decimal(closed["realized_pnl"])


async def test_history_pages_have_no_gap_even_with_newer_records(venue):
    from fd_paper_trading.execution.service import RateLimiter

    v = venue
    v.app.state.exchange_limiter = RateLimiter(rate=100, burst=100)
    for _ in range(26):
        await submit(v, order())
        await submit(v, order(side="SELL"))
    state = (await v.client.get(BASE + "/portfolio", headers=v.auth)).json()
    rows = state["history"]["entries"]
    cursor = state["history"]["before"]
    assert len(rows) == 50 and cursor == 4
    await submit(v, order())
    tail = (await v.client.get(BASE + "/history", headers=v.auth, params={"before": cursor})).json()
    assert tail["before"] is None
    assert [r["sequence"] for r in rows + tail["entries"]] == list(range(53, 0, -1))
    assert sum(Decimal(r["amount"]) for r in rows + tail["entries"]) == Decimal(state["available"])
    other = await user(v.client)
    assert (await v.client.get(BASE + "/history?before=4", headers=other)).json()["entries"] == []


async def test_concurrent_cancel_and_match_never_double_release_inventory(venue):
    v = venue
    await submit(v, order())
    price = quote_at(BTC, NOW).bid + Decimal(10)
    resting = await submit(v, order(side="SELL", limit_price=str(price)))
    v.clock.now += DAY
    cancel = {"request_id": str(uuid4())}
    path = f"/{resting['id']}/cancel"
    _, result = await asyncio.gather(v.app.state.exchange_sweeper.sweep(), submit(v, cancel, path, status=409))
    assert result["error"]["code"] == "not_pending"
    state = await wallet(v)
    assert not state["active"] and not state["holdings"]
    assert [e["kind"] for e in state["history"]["entries"]] == ["SELL", "HOLD", "BUY", "GRANT"]
