"""Exercise real row locks and the HTTP boundary using a disposable local PostgreSQL."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from fd_paper_trading.api.app import create_app
from fd_paper_trading.paper_exchange.catalogue import DAY, PAIRS
from fd_paper_trading.paper_exchange.rules import cash, spot_cost, spot_amount
from fd_paper_trading.paper_exchange.market import first_crossing, price_at, quote_at
from fd_paper_trading.persistence.base import init_db

MONDAY = int(datetime(2026, 12, 21, tzinfo=UTC).timestamp())
NOW = MONDAY + 38_482
BTC = PAIRS["BTCUSDT"]
BASE = "/api/v1/exchange"


@pytest.mark.parametrize("leader", [True, False], ids=["client-disconnect", "scheduler-lock-lost"])
async def test_stream_stops_on_disconnect_or_lost_scheduler_lock(leader):
    from unittest.mock import AsyncMock

    from starlette.websockets import WebSocket

    from fd_paper_trading.api.routes import paper_exchange
    from fd_paper_trading.paper_exchange.feed import MarketSnapshot
    from fd_paper_trading.paper_exchange.workspace import WorkspaceLimits

    # Some transports accept buffered sends even after the disconnect event.
    updates = AsyncMock(side_effect=[MarketSnapshot({"time": NOW}), AssertionError("refreshed a closed subscription")])
    receive = AsyncMock(side_effect=[
        {"type": "websocket.connect"},
        {"type": "websocket.receive", "text": '{"type":"subscribe"}'},
        {"type": "websocket.disconnect", "code": 1001},
    ])
    send = AsyncMock()
    state = SimpleNamespace(exchange_runtime=SimpleNamespace(scheduler=object(), leader=leader),
                            workspace_limits=WorkspaceLimits(),
                            exchange_feed=SimpleNamespace(market_snapshot=updates), exchange_clock=lambda: NOW)
    socket = WebSocket({"type": "websocket", "app": SimpleNamespace(state=state)}, receive, send)
    await paper_exchange.stream(socket)
    assert send.await_count == 2
    if leader:
        assert updates.await_count == 1
        assert receive.await_count == 3
    else:
        updates.assert_not_awaited()
        assert receive.await_count == 2
        closing = send.await_args.args[0]
        assert closing["type"] == "websocket.close" and closing["code"] == 1013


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
            "exchange_closed_commands", "exchange_messages", "exchange_alerts",
            "exchange_notification_preferences", "exchange_mobile_quick", "exchange_trial_challenges",
            "exchange_identity_reviews", "exchange_timed_option_terms",
            "exchange_nile_addresses", "exchange_nile_claims", "exchange_nile_credits",
            "exchange_nile_withdrawals", "exchange_nile_payout_proofs",
            "exchange_real_usdt_accounts", "exchange_real_usdt_requests",
            "exchange_real_usdt_proofs", "exchange_real_usdt_entries",
            "exchange_sessions", "exchange_recovery", "exchange_security_events", "exchange_audit",
            "exchange_members", "exchange_contestants", "exchange_authenticators", "exchange_publications",
            "exchange_copy_plans", "exchange_fill_channels", "exchange_balances", "exchange_equity",
            "exchange_quotes", "exchange_venue", "exchange_candles", "exchange_research_reports",
            "exchange_reconciliations", "exchange_statements",
            "exchange_social_profiles", "exchange_social_items", "exchange_social_saves",
            "exchange_social_reports", "exchange_social_requests", "exchange_social_appeals",
            "exchange_assignments", "exchange_operations", "exchange_bulletins", "exchange_activity_members",
            "exchange_developer_keys", "exchange_webhooks", "exchange_journal", "exchange_discipline",
            "exchange_sandbox_orders", "exchange_demo_rehearsals", "exchange_venue_order_changes",
            "exchange_venue_snapshots", "exchange_venue_events", "exchange_venue_controls", "exchange_venue_orders",
            "exchange_venue_plans", "exchange_venue_audit", "exchange_portfolio_policies",
            "exchange_strategy_versions", "exchange_strategy_decisions", "exchange_strategy_actions",
            "exchange_venue_days", "exchange_venue_postings", "exchange_venue_amendments",
            "exchange_wallets", "exchange_holdings", "exchange_trades", "exchange_entries", "exchange_following",
        }
        assert len(LocalExerciseBase.metadata.tables) == 6
        assert not set(Base.metadata.tables) & set(ExchangeBase.metadata.tables)
        assert not set(Base.metadata.tables) & set(LocalExerciseBase.metadata.tables)
        await init_db(other.state.db)
        async with other.state.db.engine.connect() as conn:
            tables = await conn.run_sync(lambda db: inspect(db).get_table_names())
        assert set(tables) == set(Base.metadata.tables)
        # Neither the classic local simulator nor a general store mounts the
        # assistant, staff permissions, or venue analytics.
        for app in (classic, other):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for path in ("/mobile/quick", "/assistant", "/community/portal", "/admin/analytics", "/developer/keys",
                             "/developer/orders", "/developer/webhooks", "/discipline", "/journal/copy-1",
                             "/connections", "/venues", "/venues/desk/statements"):
                    assert (await client.get(BASE + path)).status_code == 404
                # The optional built SPA has a catch-all GET route that returns
                # method-not-allowed for POST. Without that build there is no route.
                for path in ("/venues/desk/statements/00000000-0000-0000-0000-000000000001/ticket",
                             "/venues/desk/orders/00000000-0000-0000-0000-000000000002/amend"):
                    assert (await client.post(BASE + path, json={})).status_code in (404, 405)
                response = await client.post(BASE + "/assistant", json={"question": "Explain the current market"})
                assert response.status_code in (404, 405)
    finally:
        for app in (venue, classic, other):
            await app.state.db.engine.dispose()


async def user(client):
    identity = {"email": f"test-{uuid4().hex}@example.invalid", "password": "local-practice-123"}
    assert (await client.post("/api/v1/auth/register", json=identity)).status_code == 201
    login = (await client.post("/api/v1/auth/login", json=identity)).json()
    return {"Authorization": f"Bearer {login['access_token']}"}


@dataclass
class ScenarioClock:
    """Virtual UTC seconds. Market replay must not move authorization time."""

    now: int = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        if not isinstance(seconds, int) or seconds < 0:
            raise ValueError("Expected a non-negative number of whole seconds")
        self.now += seconds
        return self.now

    @staticmethod
    def freeze_access(monkeypatch, at=None):
        from fd_paper_trading.paper_exchange import access

        clock = ScenarioClock(access.now() if at is None else at)
        monkeypatch.setattr(access, "now", clock)
        return clock


@pytest.fixture
async def venue(exchange_database_url):
    app = create_app(database_url=exchange_database_url, paper_exchange=True, paper_only=True)
    clock = app.state.exchange_clock = ScenarioClock()
    try:
        await init_db(app.state.db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield SimpleNamespace(client=client, auth=await user(client), clock=clock, app=app)
    finally:
        await app.state.order_reads.close()
        await app.state.exchange_lab.close()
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
    components = ("spot", "futures", "options", "reserved", "available", "converted", "funding_account", "copy_value")
    assert sum(Decimal(data[key]) for key in components) == Decimal(data["equity"])
    assert Decimal(data["pnl"]) == Decimal(data["equity"]) - 10000 - Decimal(data["net_flow"])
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
    event = data["history"]["entries"][0]
    levels = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()["detail"]["book"]["asks"]
    remaining, notional = Decimal(".15"), Decimal(0)
    for level, fill in zip(levels, event["fills"]):
        amount = min(remaining, Decimal(str(level["quantity"])))
        assert Decimal(fill["quantity"]) == amount
        assert Decimal(fill["price"]) == Decimal(level["price"])
        notional += amount * Decimal(level["price"])
        remaining -= amount
    assert remaining == 0
    assert Decimal(event["price"]) == (notional / Decimal(".15")).quantize(Decimal("1e-12"))
    assert Decimal(event["price"]) > quote_at(BTC, NOW).ask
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


async def test_option_premium_cap_is_checked_at_fill_and_bound_to_the_receipt(venue):
    v = venue
    intent = dict(product="options", side="CALL", duration=300, quantity="1")
    before = await wallet(v)
    denied = await submit(v, order(**intent, max_premium="0.00000001"), status=409)
    assert denied["error"]["code"] == "premium_budget"
    after = await wallet(v)
    assert after["available"] == before["available"] and not after["active"]
    accepted = order(**intent, max_premium="1000")
    receipt = await submit(v, accepted)
    assert (await submit(v, accepted))["id"] == receipt["id"]
    await submit(v, dict(accepted, max_premium="999"), status=409)
    assert len((await wallet(v))["active"]) == 1


async def test_expiry_uses_exact_expiry_tick_and_shared_wallet(venue):
    v = venue
    await submit(v, order(product="options", side="PUT", duration=60, quantity="1"))
    await submit(v, order(product="options", side="CALL", duration=60, offset_ticks=10, quantity="1"))
    opened = await wallet(v)
    assert len(opened["active"]) == 2 and Decimal(opened["available"]) < 10000
    v.clock.now = NOW + 86400
    await v.app.state.exchange_sweeper.sweep()
    final = await wallet(v)
    assert not final["active"]
    expiry = final["history"]["entries"][:2]
    assert all(r["kind"] == "EXPIRED" and r["time"] == NOW + 60 for r in expiry)
    assert all(Decimal(r["price"]) == price_at(BTC, NOW + 60) for r in expiry)
    assert sum(Decimal(r["amount"]) for r in expiry) == price_at(BTC, NOW) - price_at(BTC, NOW + 60)
    assert (await wallet(v))["available"] == final["available"]


async def test_restart_settles_at_expiry_before_any_account_request(venue, exchange_database_url):
    """Inspect durable settlement before making the first account request."""
    from sqlalchemy import select

    from fd_paper_trading.paper_exchange.models import Entry, Trade

    v = venue
    command = order(product="options", side="CALL", duration=60, quantity="0.02")
    async with v.app.router.lifespan_context(v.app):
        trade_id = UUID((await submit(v, command))["id"])
    await v.app.state.db.engine.dispose()

    restarted = create_app(
        database_url=exchange_database_url, paper_exchange=True, paper_only=True,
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
    fills = bought["history"]["entries"][0]["fills"]
    assert sum(Decimal(f["quantity"]) for f in fills) == total
    assert Decimal(fills[0]["price"]) == quote_at(pair, NOW).ask
    gross = sum(Decimal(f["quantity"]) * Decimal(f["price"]) for f in fills)
    cost, _ = spot_amount(gross / pair.quote_per_usdt, True)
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
    messages = await mailbox(v)
    assert messages["unread"] == 52 and len(messages["items"]) == 30
    await submit(v, order())
    older = await mailbox(v, before=messages["before"])
    assert older["before"] is None and older["unread"] == 53
    assert [m["sequence"] for m in messages["items"] + older["items"]] == list(range(53, 1, -1))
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


def manage(**fields):
    return {"request_id": str(uuid4()), "quoted_at": NOW, **fields}


async def test_partial_limit_reserves_only_residue_and_consumes_depth_once(venue):
    v = venue
    page = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()
    best, second = page["detail"]["book"]["asks"][:2]
    size = Decimal(str(best["quantity"])) + Decimal("0.01")
    cmd = order(quantity=str(size), limit_price=best["price"])
    result = await submit(v, cmd)
    assert result["execution"]["resting"]
    assert Decimal(result["execution"]["remaining"]) == Decimal("0.01")
    assert (await submit(v, cmd))["replayed"]
    state = await wallet(v)
    assert len(state["active"]) == 1
    parent = state["active"][0]
    assert result["execution"]["parent_id"] == parent["id"]
    assert Decimal(state["reserved"]) == spot_cost(BTC, Decimal(best["price"]), Decimal(".01"), True)[0]
    assert Decimal(state["holdings"][0]["quantity"]) == Decimal(str(best["quantity"]))
    more = await submit(v, order(quantity="0.001"))
    assert more["execution"]["fills"][0]["price"] == second["price"]
    await submit(v, {"request_id": str(uuid4())}, f"/{parent['id']}/cancel")
    assert Decimal((await wallet(v))["reserved"]) == 0


async def test_perpetual_limit_cancel_and_trigger_with_frozen_margin(venue):
    v = venue
    cmd = order(product="futures", side="LONG", leverage=5, limit_price="48000")
    pending = await submit(v, cmd)
    state = await wallet(v)
    assert Decimal(state["reserved"]) == Decimal("96.192")
    assert Decimal(state["futures"]) == 0 and Decimal(state["equity"]) == 10000
    await submit(v, {"request_id": str(uuid4())}, f"/{pending['id']}/cancel")
    assert Decimal((await wallet(v))["available"]) == 10000
    edge = quote_at(BTC, NOW).ask - Decimal("10")
    active = await submit(v, {**cmd, "request_id": str(uuid4()), "limit_price": str(edge)})
    v.clock.now += 3600
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    assert state["active"][0]["id"] == active["id"]
    assert state["active"][0]["status"] == "ACTIVE"
    assert Decimal(state["active"][0]["entry_price"]) <= edge
    assert Decimal(state["reserved"]) == 0
    assert state["history"]["entries"][1]["entry_price"] is None


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
async def test_partial_close_margin_and_protection_preserve_original_facts(venue, side):
    v = venue
    entry = await submit(v, order(product="futures", side=side, quantity="0.02", leverage=10))
    path = "/" + entry["id"]
    original = await wallet(v)
    original_event = original["history"]["entries"][0]
    increase = manage(amount="20")
    await submit(v, increase, path + "/margin", 404, auth=await user(v.client))
    await submit(v, increase, path + "/margin")
    assert (await submit(v, increase, path + "/margin"))["replayed"]
    after = await wallet(v)
    assert Decimal(original["available"]) - Decimal(after["available"]) == 20
    change = Decimal(after["active"][0]["liquidation_price"]) - Decimal(original["active"][0]["liquidation_price"])
    assert (change < 0 if side == "LONG" else change > 0)
    await submit(v, manage(stop_loss="0"), path + "/protect", 400)
    await submit(v, manage(trail_pct="1.5"), path + "/protect")
    assert (await wallet(v))["active"][0]["plan"]["trail_pct"] == "1.5"
    await submit(v, manage(quantity="0.03"), path + "/close", 400)
    cmd = manage(quantity="0.007")
    part = await submit(v, cmd, path + "/close")
    assert part["event"] == "PARTIAL_CLOSE"
    assert (await submit(v, cmd, path + "/close"))["replayed"]
    assert Decimal((await wallet(v))["active"][0]["quantity"]) == Decimal(".013")
    await submit(v, manage(), path + "/close")
    final = await wallet(v)
    assert not final["active"]
    entries = final["history"]["entries"]
    assert entries[-2] == original_event
    assert Decimal(final["available"]) - 10000 == sum(Decimal(e["realized_pnl"]) for e in entries[:2])


async def test_stop_limit_latches_and_oco_reserves_spot_once(venue):
    v = venue
    trigger = quote_at(BTC, NOW).ask + Decimal("5")
    stop = await submit(v, order(stop_price=str(trigger), limit_price="48000"))
    v.clock.now += 3600
    await v.app.state.exchange_sweeper.sweep()
    trail = await wallet(v)
    active = trail["active"][0]
    assert active["id"] == stop["id"] and active["plan"]["triggered_at"] > NOW
    await submit(v, {"request_id": str(uuid4())}, f"/{stop['id']}/cancel")
    await submit(v, order(quoted_at=v.clock.now))
    mark = price_at(BTC, v.clock.now)
    await submit(v, order(quoted_at=v.clock.now, side="SELL", take_profit=str(mark + 5), stop_loss=str(mark - 5)))
    assert Decimal((await wallet(v))["holdings"][0]["available"]) == 0
    v.clock.now += 600
    await v.app.state.exchange_sweeper.sweep()
    final = await wallet(v)
    assert not final["holdings"] and not final["active"]
    assert final["history"]["entries"][0]["plan"]["exit"] in {"TAKE_PROFIT", "STOP_LOSS"}


@pytest.mark.parametrize("field,reason", [
    ("stop_loss", "STOP_LOSS"), ("take_profit", "TAKE_PROFIT"), ("trail_pct", "TRAILING"),
])
async def test_long_protection_replays_first_trigger(venue, field, reason):
    v = venue
    mark = price_at(BTC, NOW)
    level = {"stop_loss": str(mark - 10), "take_profit": str(mark + 10), "trail_pct": "0.1"}[field]
    await submit(v, order(product="futures", side="LONG", leverage=5, quantity="0.001", **{field: level}))
    v.clock.now += 7200
    peak = mark
    for ts in range(NOW + 2, v.clock.now + 1, 2):
        current = price_at(BTC, ts)
        peak = max(peak, current)
        if {"stop_loss": current <= mark - 10, "take_profit": current >= mark + 10,
            "trail_pct": current <= peak * Decimal("0.999")}[field]:
            break
    else:
        pytest.fail("fixture never crossed")
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    top = state["history"]["entries"][0]
    assert top["reason"] == reason and top["time"] == ts
    assert not state["active"]


async def test_funding_applies_once_to_isolated_margin(venue):
    v = venue
    opened = await submit(v, order(product="futures", side="SHORT", leverage=2))
    state = await wallet(v)
    v.clock.now = state["active"][0]["plan"]["next_funding"]
    await v.app.state.exchange_sweeper.sweep()
    after = await wallet(v)
    assert (await wallet(v))["history"] == after["history"]
    row = after["history"]["entries"][0]
    assert row["kind"] == "FUNDING" and Decimal(row["funding"]) > 0
    assert Decimal(row["amount"]) == 0 and after["available"] == state["available"]
    await submit(v, manage(quoted_at=v.clock.now), f"/{opened['id']}/close")
    final = await wallet(v)
    assert Decimal(final["available"]) - 10000 == Decimal(final["history"]["entries"][0]["realized_pnl"])


async def test_replay_caps_history_and_never_moves_the_venue_clock(venue):
    path = BASE + "/replay?symbol=BTCUSDT"
    assert (await venue.client.get(path + "&limit=301")).status_code == 422
    assert (await venue.client.get(BASE + "/replay?symbol=FAKEUSD")).status_code == 404
    samples = (await venue.client.get(path + f"&limit=3&until={NOW + DAY}")).json()["samples"]
    assert [s["time"] for s in samples] == [NOW - 4, NOW - 2, NOW]
    assert Decimal(samples[-1]["price"]) == price_at(BTC, NOW)
    assert Decimal(samples[-1]["ask"]) == quote_at(BTC, NOW).ask
    earliest = (await venue.client.get(path + "&until=4")).json()["samples"]
    assert [s["time"] for s in earliest] == [2, 4]
    assert venue.clock.now == NOW


async def test_v1_ledger_upgrade_is_idempotent_and_refuses_source_changes(venue):
    from sqlalchemy import text

    from fd_paper_trading.paper_exchange.schema import upgrade

    v = venue
    opened = await submit(v, order(product="futures", side="LONG", leverage=5))
    trade_id = UUID(opened["id"])
    engine = v.app.state.db.engine
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE exchange_entries SET detail=NULL WHERE trade_id=:id"), {"id": trade_id})
        await upgrade(conn, "local_synthetic")
    await submit(v, manage(amount="10"), f"/{trade_id}/margin")
    await submit(v, manage(quantity="0.005"), f"/{trade_id}/close")
    async with engine.begin() as conn:
        await upgrade(conn, "local_synthetic")
    event = (await wallet(v))["history"]["entries"][-2]
    assert event["kind"] == "OPEN"
    assert Decimal(event["quantity"]) == Decimal("0.01")
    assert Decimal(event["collateral"]) == Decimal(opened["execution"]["collateral"])
    with pytest.raises(ValueError, match="another quote source"):
        async with engine.begin() as conn:
            await upgrade(conn, "public")


async def test_recorded_book_staleness_cancel_and_gap_protection(venue):
    from fd_paper_trading.paper_exchange.recording import RecordedTape

    v = venue
    tape = v.app.state.exchange_tape = RecordedTape()
    # Only the test user reads this in-memory feed. No external requests.
    async def publish(t, price):
        v.clock.now = t
        tape.data.accept({"stream": "btcusdt@ticker", "data": {
            "E": t * 1000, "c": price, "o": "100", "h": "105", "l": "70", "v": "100",
        }}, t)
        tape.data.accept({"stream": "btcusdt@depth20", "data": {
            "lastUpdateId": t, "bids": [[str(price - 1), "10"]], "asks": [[str(price + 1), "10"]],
        }}, t)
        async with v.app.state.db.session_factory() as session:
            await tape.record(session, t)
    await publish(NOW, 100)
    alerts = BASE + "/alerts"
    alert = {"symbol": BTC.symbol, "direction": "above", "target": "101"}
    assert (await v.client.post(alerts, headers=v.auth, json=alert)).status_code == 200
    pending = await submit(v, order(quantity="2", limit_price="90"))
    v.clock.now += 6
    assert not tape.frame(BTC.symbol, v.clock.now).tradable
    assert (await v.client.post(alerts, headers=v.auth, json={**alert, "target": "102"})).status_code == 409
    await submit(v, order(quoted_at=v.clock.now, quantity="2"), status=409)
    await submit(v, {"request_id": str(uuid4())}, f"/{pending['id']}/cancel")
    assert Decimal((await wallet(v))["available"]) == 10000
    await publish(NOW + 15, 100)
    await submit(v, order(product="futures", side="LONG", leverage=2, limit_price="95",
                          stop_loss="90", quantity="2", quoted_at=v.clock.now))
    await publish(NOW + 25, 85)
    await publish(NOW + 30, 100)
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    assert not state["active"]
    assert [e["kind"] for e in state["history"]["entries"][:2]] == ["STOP_LOSS", "OPEN"]
    assert Decimal(state["history"]["entries"][0]["price"]) == 84
    assert state["history"]["entries"][0]["time"] == NOW + 25
    samples = (await v.client.get(BASE + "/replay?symbol=BTCUSDT")).json()["samples"]
    assert [s["time"] - NOW for s in samples] == [0, 15, 25, 30]
    assert Decimal(samples[2]["ask"]) == 86
    assert samples[2]["depth_event_at"] is None and samples[2]["depth_received_at"] == NOW + 25
    await publish(NOW + 40, 101)
    await publish(NOW + 50, 99)
    await v.app.state.exchange_sweeper.sweep()
    messages = (await mailbox(v, category="price"))["items"]
    assert [(r["kind"], r["time"]) for r in messages] == [("PRICE_ABOVE", NOW + 40)]
    # Restarted marks can value a position but may not authorize another fill.
    tape.ready.clear()
    await submit(v, order(quoted_at=v.clock.now, quantity="2"), status=409)


async def command(v, path, status=200, auth=None, **fields):
    data = {"request_id": str(uuid4()), **fields}
    r = await v.client.post(BASE + path, headers=auth or v.auth, json=data)
    assert r.status_code == status, r.text
    return r.json()


async def test_funded_copy_is_opt_in_isolated_idempotent_and_uses_shared_depth(venue):
    v = venue
    await v.client.put(BASE + "/following/kai", headers=v.auth, json={"enabled": True})
    await submit(v, order(symbol="LTCUSDT", quantity="1"))
    initial = await wallet(v)
    assert initial["copies"] == []
    args = dict(leader="kai", budget="1000", fixed="200", mirror=True, **manage())
    first, second = await asyncio.gather(*(command(v, "/copies", **args) for _ in range(2)))
    assert first["id"] == second["id"] and first["replayed"] != second["replayed"]
    ident = first["id"]
    path = "/copies/" + ident
    state = await wallet(v)
    plan = state["copies"][0]
    assert Decimal(state["available"]) == Decimal(initial["available"]) - 1000
    assert state["holdings"] == initial["holdings"] and plan["fills"] == 1
    assert plan["next_signal_at"] == plan["last_bar"] + 4 * 3600
    assert Decimal("800") <= Decimal(plan["cash"]) < Decimal("800.001")
    assert Decimal(plan["quantity"]) > 0
    await submit(v, order(symbol="LTCUSDT", side="SELL", quantity="2"), status=400)
    await command(v, "/copies", 409, **{**args, "request_id": str(uuid4())})
    await command(v, path, 404, auth=await user(v.client), operation="stop")
    await command(v, path, operation="pause")
    paused = (await wallet(v))["copies"][0]
    assert paused["status"] == "PAUSED" and "next_signal_at" not in paused
    await command(v, path, operation="resume")
    await command(v, path, operation="stop")
    state = await wallet(v)
    assert not state["copies"] and state["holdings"] == initial["holdings"]
    rows = (await v.client.get(BASE + "/history?section=copy&leader=kai", headers=v.auth)).json()["entries"]
    assert [r["kind"] for r in rows] == [
        "COPY_STOP", "COPY_SELL", "COPY_EXIT", "COPY_RESUME", "COPY_PAUSE", "COPY_BUY", "COPY_START",
    ]
    assert all(r["copy_id"] == ident for r in rows)
    copies = [m for m in (await mailbox(v))["items"] if m.get("leader")]
    assert [m["kind"] for m in copies] == ["COPY_SELL", "COPY_BUY"]
    assert all(m["copy_id"] == ident for m in copies)
    assert "realized_pnl" not in rows[0]
    assert Decimal(rows[0]["plan_pnl"]) == Decimal(rows[1]["realized_pnl"])
    assert Decimal(rows[0]["plan_pnl"]) == Decimal(state["available"]) - Decimal(initial["available"])
    assert Decimal(rows[1]["fee"]) > 0 and rows[-2]["fills"]
    # Minimum fixed spend includes fees. Rounding to lots must not suppress it.
    minimum = await command(v, "/copies", leader="kai", budget="10", fixed="1", mirror=True, quoted_at=NOW)
    small = (await wallet(v))["copies"][0]
    assert small["fills"] == 1 and Decimal(9) <= Decimal(small["cash"]) < Decimal("9.001")
    await command(v, "/copies/" + minimum["id"], operation="stop")


async def test_copy_restarts_without_browser_and_consumes_each_closed_signal_once(venue):
    from fd_paper_trading.paper_exchange.sweeper import ExchangeSweeper
    from fd_paper_trading.paper_exchange.leaders import STEP

    v = venue
    opened = await command(v, "/copies", leader="kai", budget="1000", quoted_at=NOW)
    assert (await wallet(v))["copies"][0]["fills"] == 0
    v.clock.now = MONDAY + DAY
    worker = ExchangeSweeper(v.app)
    await asyncio.gather(worker.sweep(), worker.sweep())
    state = await wallet(v)
    plan = state["copies"][0]
    assert plan["fills"] == 1
    assert Decimal(plan["quantity"]) == Decimal("0.8")
    assert plan["last_bar"] == v.clock.now
    v.clock.now += STEP
    await worker.sweep()
    assert (await wallet(v))["copies"][0]["fills"] == 1
    path = "/copies/" + opened["id"]
    await command(v, path, operation="pause")
    v.clock.now = MONDAY + 2 * DAY
    await worker.sweep()
    await command(v, path, operation="resume")
    await worker.sweep()
    assert (await wallet(v))["copies"][0]["fills"] == 1
    await command(v, path, operation="stop")


async def test_copy_loss_cut_applies_to_isolated_budget_even_while_paused(venue):
    v = venue
    # Spot fee and spread alone exceed this deliberately tiny threshold.
    plan = await command(v, "/copies", leader="kai", budget="500", fixed="250",
                         stop_pct="0.001", mirror=True, quoted_at=NOW)
    await command(v, "/copies/" + plan["id"], operation="pause")
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    assert state["copies"] == [] and not state["holdings"]
    assert state["history"]["entries"][0]["reason"] == "STOP_LOSS"
    assert 9990 < Decimal(state["available"]) < 10000


async def test_cash_transfer_conversion_withdrawal_and_reset_conserve_equity(venue):
    v = venue
    start = await wallet(v)
    request = dict(operation="deposit", amount="150", request_id=str(uuid4()))
    await command(v, "/assets", **request)
    assert (await command(v, "/assets", **request))["replayed"]
    await command(v, "/assets", operation="transfer_in", amount="50")
    await command(v, "/assets", operation="transfer_out", amount="20")
    await command(v, "/assets", operation="withdraw", amount="40")
    state = await wallet(v)
    assert Decimal(state["funding_account"]) == 80 and Decimal(state["available"]) == 10030
    assert Decimal(state["equity"]) == 10110 and Decimal(state["pnl"]) == 0
    fx = dict(operation="convert", quoted_at=NOW, from_asset="USDT", to_asset="JPY", amount="100")
    await command(v, "/assets", **fx)
    state = await wallet(v)
    assert Decimal(state["currencies"][0]["amount"]) == 15000
    assert Decimal(state["equity"]) == 10110
    await command(v, "/assets", 400, **{**fx, "from_asset": "JPY", "to_asset": "USDT", "amount": "14999.99999999"})
    await command(v, "/assets", 409, operation="reset", expected_sequence=state["sequence"], confirm="RESET")
    await command(v, "/assets", **{**fx, "from_asset": "JPY", "to_asset": "USDT", "amount": "15000"})
    await command(v, "/assets", 409, operation="reset", expected_sequence=start["sequence"], confirm="RESET")
    state = await wallet(v)
    await command(v, "/assets", operation="reset", expected_sequence=state["sequence"], confirm="RESET")
    reset = await wallet(v)
    assert Decimal(reset["equity"]) == 10000 and Decimal(reset["net_flow"]) == 0
    assert reset["history"]["entries"][0]["kind"] == "RESET" and len(reset["history"]["entries"]) == 8


async def test_asset_guards_conversion_and_filtered_export_are_owner_scoped(venue):
    v = venue
    await command(v, "/assets", 422, operation="deposit", amount="100", address="unsupported")
    await command(v, "/assets", 400, operation="withdraw", amount="10")
    await command(v, "/assets", 400, operation="transfer_out", amount="10001")
    await command(v, "/assets", 422, operation="reset", expected_sequence=1)
    await command(v, "/assets", 422, operation="deposit", amount="-1")
    await command(v, "/copies", 400, leader="kai", budget="20", fixed="25", quoted_at=NOW)
    await command(v, "/copies", 400, leader="kai", budget="15000", quoted_at=NOW)
    await command(v, "/copies", 404, leader="unknown", budget="100", quoted_at=NOW)
    await command(v, "/assets", 400, operation="convert", amount="1", quoted_at=NOW,
                  from_asset="USDT", to_asset="USD")
    await command(v, "/assets", operation="convert", amount="50", quoted_at=NOW,
                  from_asset="USDT", to_asset="BTC")
    state = await wallet(v)
    assert Decimal(state["holdings"][0]["quantity"]) > 0 and Decimal(state["available"]) >= 9950
    await command(v, "/assets", 400, operation="convert", amount="99999", quoted_at=NOW,
                  from_asset="BTC", to_asset="USDT")
    await command(v, "/assets", 409, operation="reset", expected_sequence=state["sequence"], confirm="RESET")
    await submit(v, order())
    csv = (await v.client.get(BASE + "/history.csv?section=assets", headers=v.auth))
    assert csv.status_code == 200 and "text/csv" in csv.headers["content-type"]
    assert csv.text.count(",BTCUSDT,spot,BUY,") == 1
    assert len(csv.text.splitlines()) == 3 and ",USDT," in csv.text
    other = await user(v.client)
    assert len((await v.client.get(BASE + "/history.csv", headers=other)).text.splitlines()) == 1
    assert (await v.client.get(BASE + "/history.csv")).status_code == 401
    v.clock.now += 3600
    await wallet(v)
    points = (await v.client.get(BASE + "/performance", headers=v.auth)).json()
    assert [p["time"] for p in points] == [NOW, v.clock.now]
    assert not (await v.client.get(BASE + "/performance", headers=other)).json()


async def test_transfer_competes_with_copy_for_the_same_cash(venue):
    v = venue
    await wallet(v)
    transfer, start = await asyncio.gather(
        v.client.post(BASE + "/assets", headers=v.auth, json={
            "request_id": str(uuid4()), "operation": "transfer_out", "amount": "9000",
        }),
        v.client.post(BASE + "/copies", headers=v.auth, json={
            "request_id": str(uuid4()), "budget": "9000", "leader": "kai", "quoted_at": NOW,
        }),
    )
    assert sorted([transfer.status_code, start.status_code]) == [200, 400]
    state = await wallet(v)
    assert Decimal(state["available"]) == 1000 and Decimal(state["equity"]) == 10000
    assert Decimal(state["funding_account"]) + Decimal(state["copy_value"]) == 9000
    assert state["sequence"] == 2
    if start.is_success:
        await command(v, "/copies/" + start.json()["id"], operation="stop")


async def test_public_copy_waits_for_closed_bars_and_settles_once_across_feed_gaps(venue):
    import time

    from fd_paper_trading.paper_exchange.leaders import STEP
    from fd_paper_trading.paper_exchange.recording import RecordedTape

    v = venue
    tape = v.app.state.exchange_tape = RecordedTape()
    symbol = "LTCUSDT"
    end = NOW - NOW % STEP

    async def publish(ts):
        v.clock.now = ts
        tape.data.accept({"stream": "ltcusdt@ticker", "data": {
            "E": ts * 1000, "c": "40", "o": "40", "h": "41", "l": "39", "v": "100",
        }}, ts)
        tape.data.accept({"stream": "ltcusdt@depth", "data": {
            "e": "depthUpdate", "s": symbol, "U": ts, "u": ts, "E": ts * 1000,
        }}, ts)
        tape.data.accept({"stream": "ltcusdt@depth20", "data": {
            "lastUpdateId": ts, "asks": [["41", "10"]], "bids": [["39", "1"]],
        }}, ts)
        async with v.app.state.db.session_factory() as session:
            await tape.record(session, ts)

    await publish(NOW)
    key = symbol, "4h"
    tape.data.bars[key] = time.monotonic(), [
        dict(time=end - i * STEP, open="40", close="40", high="41", low="39", volume=1)
        for i in range(140, 0, -1)
    ]
    args = dict(leader="kai", budget="500", fixed="100", mirror=True, quoted_at=NOW)
    ranking = (await v.client.get(BASE + "/leaders")).json()
    assert not ranking["leaders"] and "kai" in ranking["waiting"]
    await command(v, "/copies", 409, **args)
    tape.data.closed[key] = end - STEP
    ranking = (await v.client.get(BASE + "/leaders")).json()
    assert [row["id"] for row in ranking["leaders"]] == ["kai"]
    plan = await command(v, "/copies", **args)
    qty = Decimal((await wallet(v))["copies"][0]["quantity"])
    assert 2 < qty < 3
    v.clock.now += 10
    path = "/copies/" + plan["id"]
    stop = dict(request_id=str(uuid4()), operation="stop")
    await command(v, path, **stop)
    assert (await wallet(v))["copies"][0]["status"] == "EXITING"
    sweep = v.app.state.exchange_sweeper.sweep
    await publish(NOW + 11)
    await sweep()
    await sweep()
    partial = await wallet(v)
    assert Decimal(partial["copies"][0]["quantity"]) == qty - 1
    assert Decimal(partial["available"]) == 9500
    for ts in [NOW + 12, NOW + 13]:
        await publish(ts)
        await sweep()
    assert (await command(v, path, **stop))["replayed"]
    result = await wallet(v)
    rows = result["history"]["entries"]
    assert not result["copies"] and [r["kind"] for r in rows].count("COPY_STOP") == 1
    assert sum(Decimal(r["realized_pnl"]) for r in rows if r["kind"] == "COPY_SELL") == (
        Decimal(result["available"]) - 10000
    )


async def test_copy_tracks_filled_entries_and_exits_then_reuses_its_own_cash(venue):
    from fd_paper_trading.paper_exchange.leaders import STEP

    v = venue
    v.clock.now = MONDAY
    # The synthetic XRP 3/9 crossover goes long, flat, long on these UTC closes.
    plan = await command(v, "/copies", leader="nova", budget="100", quoted_at=MONDAY)
    sweep = v.app.state.exchange_sweeper.sweep
    for index, fills, long in [(1, 1, True), (2, 1, True), (7, 2, False), (15, 3, True)]:
        v.clock.now = MONDAY + index * STEP
        await sweep()
        state = await wallet(v)
        copy = state["copies"][0]
        assert copy["fills"] == fills and bool(Decimal(copy["quantity"])) == long
        assert copy["status"] == "RUNNING" and Decimal(state["available"]) == 9900
        assert Decimal(state["pnl"]) == Decimal(copy["pnl"])
    await command(v, "/copies/" + plan["id"], operation="stop")
    rows = (await wallet(v))["history"]["entries"]
    assert sum(Decimal(r["realized_pnl"]) for r in rows if r["kind"] == "COPY_SELL") == Decimal(rows[0]["plan_pnl"])


async def mailbox(v, auth=None, **params):
    r = await v.client.get(BASE + "/messages", headers=auth or v.auth, params=params)
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    return r.json()


async def test_inbox_is_private_atomic_and_read_cursor_does_not_clear_arrivals(venue):
    v = venue
    other = await user(v.client)
    for path in ("/messages", "/alerts"):
        assert (await v.client.get(BASE + path)).status_code == 401
    payload = order()
    await submit(v, order(quantity="9999999"), status=400)
    await submit(v, order(limit_price="1000"))
    assert (await mailbox(v))["unread"] == 0
    filled = await submit(v, payload)
    assert (await submit(v, payload))["replayed"]
    first = await mailbox(v, category="trade")
    assert first["unread"] == 1 and len(first["items"]) == 1
    row = first["items"][0]
    assert row["trade_id"] == filled["id"] and row["sequence"] == 3 and row["kind"] == "BUY"
    assert Decimal(row["quantity"]) == Decimal("0.01")
    assert not (await mailbox(v, other))["items"]
    route = BASE + "/messages/read"
    assert (await v.client.post(route, headers=other, json={"id": row["id"]})).status_code == 404
    await submit(v, order(side="SELL"))
    state = await wallet(v)
    assert state["inbox"]["unread"] == 2 and state["inbox"]["kind"] == "SELL"
    for _ in range(2):
        marked = await v.client.post(route, headers=v.auth, json={"through": first["latest_id"]})
        assert marked.status_code == 200 and marked.json()["unread"] == 1
    unseen = (await mailbox(v, unread=True))["items"]
    assert [r["kind"] for r in unseen] == ["SELL"]
    assert (await v.client.post(route, headers=v.auth, json={"id": unseen[0]["id"]})).json()["unread"] == 0
    assert (await wallet(v))["sequence"] == state["sequence"]


async def test_price_alerts_replay_reversals_once_without_wallet_trades(venue):
    from fd_paper_trading.paper_exchange.sweeper import ExchangeSweeper

    v = venue
    before = await wallet(v)
    path = BASE + "/alerts"
    mark = price_at(BTC, NOW)
    target = mark - 50
    async def create(price, direction="below"):
        return await v.client.post(path, headers=v.auth, json={
            "symbol": BTC.symbol, "direction": direction, "target": str(price),
        })
    assert (await create(mark)).status_code == 400
    assert (await create(mark - Decimal(".001"))).status_code == 400
    assert (await create(target, "above")).status_code == 400
    responses = await asyncio.gather(create(target), create(target))
    assert sorted(r.status_code for r in responses) == [200, 409]
    remove = path + "/" + (await create(mark + 100, "above")).json()["id"]
    other = await user(v.client)
    assert not (await v.client.get(path, headers=other)).json()
    assert (await v.client.delete(remove, headers=other)).status_code == 404
    assert (await v.client.delete(remove, headers=v.auth)).status_code == 204
    assert (await wallet(v))["inbox"]["alerts"] == 1
    v.clock.now += 3600
    hit = first_crossing(BTC, NOW, v.clock.now, target, below=True)
    assert hit and price_at(BTC, v.clock.now) > target
    await asyncio.gather(ExchangeSweeper(v.app).sweep(), ExchangeSweeper(v.app).sweep())
    messages = await mailbox(v, category="price")
    assert len(messages["items"]) == messages["unread"] == 1
    fired = messages["items"][0]
    assert fired["kind"] == "PRICE_BELOW" and fired["time"] == hit
    assert Decimal(fired["price"]) == price_at(BTC, hit)
    assert not (await v.client.get(path, headers=v.auth)).json()
    state = await wallet(v)
    assert state["sequence"] == before["sequence"] and state["equity"] == before["equity"]


async def test_warnings_fire_once_before_expiry_and_near_liquidation(venue):
    v = venue
    sweep = v.app.state.exchange_sweeper.sweep
    opened = await submit(v, order(product="futures", side="SHORT", leverage=100))
    await submit(v, order(product="options", side="PUT", duration=60))
    await submit(v, order(product="options", side="CALL", duration=300))
    risk = (await mailbox(v, category="risk"))["items"]
    assert len(risk) == 1 and risk[0]["kind"] == "LIQUIDATION_RISK"
    assert risk[0]["trade_id"] == opened["id"] and Decimal(risk[0]["liquidation_price"]) > price_at(BTC, NOW)
    for elapsed, expected in [(44, []), (46, ["OPTION_DUE"]), (60, ["EXPIRED", "OPTION_DUE"]),
                              (240, ["OPTION_DUE", "EXPIRED", "OPTION_DUE"])]:
        v.clock.now = NOW + elapsed
        await sweep()
        await sweep()
        rows = (await mailbox(v, category="option"))["items"]
        assert [r["kind"] for r in rows] == expected
    v.clock.now += DAY
    await sweep()
    risk = (await mailbox(v, category="risk"))["items"]
    assert [m["kind"] for m in risk] == ["LIQUIDATED", "LIQUIDATION_RISK"]
    assert [m["kind"] for m in (await mailbox(v, category="option"))["items"]] == [
        "EXPIRED", "OPTION_DUE", "EXPIRED", "OPTION_DUE"
    ]
