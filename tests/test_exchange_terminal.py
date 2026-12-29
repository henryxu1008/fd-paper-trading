"""OCO execution and venue-level stream isolation with disposable PostgreSQL."""

import asyncio
import base64
import gzip
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text, update
from starlette.websockets import WebSocket

from fd_paper_trading.api.routes import paper_exchange as routes
from fd_paper_trading.paper_exchange import feed as snapshots
from fd_paper_trading.paper_exchange.market import quote_at
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.persistence.models import User, UserGroup
from test_exchange_risk import Samples
from test_paper_exchange import BASE, BTC, NOW, command, order, submit, user, venue, wallet


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("leg", ["stop", "limit"])
async def test_oco_first_execution_cancels_the_other_leg_even_after_a_partial(venue, side, leg):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    buy = side == "BUY"
    if not buy:
        await submit(v, order(quantity="2"))
    pair = order(oco=True, limit_price="95" if buy else "105", stop_price="106" if buy else "94",
                 side=side, quantity="2")
    hold = await submit(v, pair)
    assert (await submit(v, pair))["replayed"]
    before = await wallet(v)
    assert len(before["active"]) == 1
    if buy:
        assert Decimal(before["reserved"]) == Decimal("212.212")
    else:
        assert Decimal(before["holdings"][0]["available"]) == 0
    stop = 110 if buy else 90
    limit = 90 if buy else 110
    tape.publish(1, limit if leg == "limit" else stop, depth=1)
    tape.publish(2, stop if leg == "limit" else limit)
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    fills = [row for row in state["history"]["entries"] if row["kind"] == side and row["time"] > NOW]
    assert len(fills) == 1 and Decimal(fills[0]["quantity"]) == 1
    assert fills[0]["plan"]["oco_leg"] == leg
    assert fills[0]["time"] == NOW + 1
    if leg == "limit":
        [rest] = state["active"]
        assert rest["id"] == hold["id"] and rest["plan"]["oco_leg"] == "limit"
        await submit(v, {"request_id": str(uuid4())}, f"/{hold['id']}/cancel")
    final = await wallet(v)
    assert not final["active"] and Decimal(final["reserved"]) == 0
    assert Decimal(final["holdings"][0]["available"]) == 1


async def test_oco_invalid_and_gap_cannot_overdraw(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    for change in ({"limit_price": "101"}, {"stop_price": None}, {"take_profit": "180"}):
        await submit(v, {**order(oco=True, stop_price="106", limit_price="95"), **change}, status=400)
    await submit(v, order(oco=True, stop_price="106", limit_price="95", quantity="90"))
    tape.publish(1, 2000, depth=100)
    await v.app.state.exchange_sweeper.sweep()
    state = await wallet(v)
    assert not state["active"] and not state["holdings"] and Decimal(state["available"]) == 10000
    assert state["history"]["entries"][0]["reason"] == "insufficient_usdt"


async def test_synthetic_oco_replays_first_quote_crossing(venue):
    v = venue
    ask = quote_at(BTC, NOW).ask
    await submit(v, order(oco=True, limit_price=str(ask - 5), stop_price=str(ask + 5)))
    v.clock.now += 3600
    first = next(t for t in range(NOW + 2, v.clock.now, 2) if abs(quote_at(BTC, t).ask - ask) >= 5)
    await v.app.state.exchange_sweeper.sweep()
    result = (await wallet(v))["history"]["entries"][0]
    assert result["time"] == first
    assert result["plan"]["oco_leg"] == ("limit" if quote_at(BTC, first).ask < ask else "stop")


async def test_market_coalescing_and_read_only_account_frames(venue, monkeypatch):
    v = venue
    state = v.app.state
    feed = state.exchange_feed
    one = UUID((await wallet(v))["user"]["id"])
    two = UUID((await wallet(v, await user(v.client)))["user"]["id"])
    await submit(v, order(product="options", side="CALL", duration=60))
    v.clock.now += 120
    stale = await wallet(v)
    assert stale["active"] and stale["history"]["entries"][0]["kind"] == "PREMIUM"
    direct = await snapshots._market_data(state, v.clock.now, BTC.symbol, "1m", 240)
    market = AsyncMock(wraps=snapshots._market_data)
    view = AsyncMock(wraps=snapshots.observed_portfolio)
    monkeypatch.setattr(snapshots, "_market_data", market)
    monkeypatch.setattr(snapshots, "observed_portfolio", view)
    with monkeypatch.context() as guard:
        guard.setattr(Exchange, "synchronize", AsyncMock(side_effect=AssertionError("a read advanced matching")))
        rows = await asyncio.gather(*(routes._snapshot(state, BTC.symbol, "1m") for _ in range(8)))
        assert market.await_count == 1
        assert direct["revision"] == 0 and all(row == direct for row in rows)
        data = await asyncio.gather(*(feed.account(one, v.clock.now) for _ in range(8)))
        assert view.await_count == 1
        assert all(d["user"]["id"] == str(one) and d["active"] for d in data)
        assert not (await feed.account(two, v.clock.now))["active"]
        assert view.await_count == 2
        assert (await v.client.get(BASE + "/portfolio", headers=v.auth)).json() == stale
    await state.exchange_sweeper.sweep()
    v.clock.now += 2
    after = await feed.account(one, v.clock.now)
    assert not after["active"] and after["history"]["entries"][0]["kind"] == "EXPIRED"
    await feed.close()


async def test_history_queries_follow_committed_sequences_not_feed_frames(venue):
    v = venue
    state = v.app.state
    feed = state.exchange_feed
    first = await wallet(v)
    other = await wallet(v, await user(v.client))
    owner, second = (UUID(page["user"]["id"]) for page in (first, other))
    async with state.db.session_factory() as db:
        engine = db.bind.sync_engine
    queries = []

    def count(conn, cursor, statement, *args):
        if "FROM exchange_entries" in statement and "LEFT OUTER JOIN exchange_trades" in statement:
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        for offset in (0, 1, 2, 3):
            assert (await feed.account(owner, NOW + offset))["history"] == first["history"]
        assert len(queries) == 1
        assert (await feed.account(second, NOW + 3))["history"] == other["history"]
        assert len(queries) == 2  # same sequence and time, different owner
        await submit(v, order())
        queries.clear()
        refreshed = await feed.account(owner, NOW + 4)
        reconnected = await feed.account(owner, NOW + 5)
        assert len(queries) == 1
        assert refreshed["history"] == reconnected["history"] == (await wallet(v))["history"]
        assert refreshed["history"]["entries"][0]["kind"] == "BUY"
    finally:
        event.remove(engine, "before_cursor_execute", count)


async def test_stream_reuses_only_public_text_for_the_current_book(venue, monkeypatch):
    v = venue
    state = v.app.state
    feed = state.exchange_feed
    auth = await user(v.client)
    await submit(v, order())
    one, two = await wallet(v), await wallet(v, auth)
    monkeypatch.setattr(state.exchange_tape, "revision", 1, raising=False)

    async def subscribe(headers=None, encoding=None):
        hello = {"type": "subscribe", "delta": True, "encoding": encoding}
        if headers:
            hello["token"] = headers["Authorization"].split()[1]
        receive = AsyncMock(side_effect=[
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": json.dumps(hello)},
            {"type": "websocket.disconnect", "code": 1001},
        ])
        send = AsyncMock()
        await routes.stream(WebSocket({"type": "websocket", "app": v.app}, receive, send), BTC.symbol)
        return send.await_args.args[0]["bytes" if not headers and encoding == "gzip" else "text"]

    first, second, *public = await asyncio.gather(subscribe(v.auth), subscribe(auth),
                                                 *(subscribe() for _ in range(16)))
    # The very same encoded public string can be sent to every anonymous socket.
    assert all(frame is public[0] for frame in public)
    assert feed.stats()["market"]["misses"] == 1
    market = json.loads(public[0])["market"]
    assert market["revision"] == 1 and len(market["detail"]["candles"]) == 240
    assert json.loads(first) == {"market": market, "account": one}
    assert json.loads(second) == {"market": market, "account": two}
    assert json.loads(public[0]) == {"market": market}
    frame = await feed.market_snapshot(NOW, BTC.symbol, "1m", 240)
    assert json.loads(frame.private_text(one, delta=True)) == {
        "market": market, "account_delta": {k: v for k, v in one.items() if k != "history"},
    }
    assert json.loads(frame.public_text) == {"market": market}
    packed, again, private = await asyncio.gather(subscribe(encoding="gzip"), subscribe(encoding="gzip"),
                                                   subscribe(v.auth, "gzip"))
    assert packed is again and len(packed) < len(public[0].encode())
    assert gzip.decompress(packed) == public[0].encode()
    assert await subscribe(encoding="other") == public[0]
    assert json.loads(private) == {"market": market, "account": one}
    assert await subscribe(encoding="market-gzip") == public[0]
    shared = base64.b64encode(packed).decode("ascii")
    for headers, owner in ((auth, two), (v.auth, one)):
        private = json.loads(await subscribe(headers, "market-gzip"))
        assert private == {"market_gzip": shared, "account": owner}
        delta = json.loads(frame.private_text(owner, delta=True, packed_market=True))
        assert delta == {"market_gzip": shared, "account_delta": {k: v for k, v in owner.items() if k != "history"}}
    state.exchange_tape.revision = 2
    updated = json.loads(await subscribe(v.auth, "market-gzip"))
    assert updated["market_gzip"] != shared and updated["account"] == one
    assert json.loads(gzip.decompress(base64.b64decode(updated["market_gzip"])))["market"]["revision"] == 2
    assert json.loads(gzip.decompress(await subscribe(encoding="gzip")))["market"]["revision"] == 2
    assert json.loads(await subscribe())["market"]["revision"] == 2
    other = await feed.market_snapshot(NOW, "ETHUSDT", "1m", 240)
    assert json.loads(other.public_text)["market"]["detail"]["symbol"] == "ETHUSDT"


async def test_account_queries_are_bounded_by_populated_sections(venue, monkeypatch):
    v = venue
    v.clock.freeze_access(monkeypatch)
    state = v.app.state
    feed = state.exchange_feed
    first = await wallet(v)
    owner = UUID(first["user"]["id"])
    async with state.db.session_factory.begin() as db:
        group = UserGroup(name="feed", config={"max_subscriptions": 17})
        db.add(group)
        await db.flush()
        await db.execute(update(User).where(User.id == owner).values(group_id=group.id))
    await feed.account(owner, NOW)
    engine = state.db.engine.sync_engine
    queries = []

    def count(conn, cursor, statement, *args):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert await feed.account(owner, NOW + 1) == first
        assert len(queries) <= 3  # shared lock, section checks + profile, inbox
        assert all("password_hash" not in statement for statement in queries)
        queries.clear()
        socket = SimpleNamespace(app=v.app, state=SimpleNamespace())
        assert await routes.stream_identity(socket, v.auth["Authorization"].split()[1]) == (owner, 17)
        assert len(queries) == 1  # live session, active owner + group limits
        queries.clear()
        assert await wallet(v) == first
        assert len(queries) <= 5  # authentication + empty projection + history
        await submit(v, order())
        queries.clear()
        changed = await feed.account(owner, NOW + 2)
        assert changed["holdings"] and changed["history"]["entries"][0]["kind"] == "BUY"
        assert len(queries) <= 5
        await submit(v, order(limit_price="12000"))
        await command(v, "/copies", leader="kai", budget="1000", quoted_at=NOW)
        await command(v, "/assets", operation="convert", from_asset="USDT", to_asset="EUR",
                      amount="100", quoted_at=NOW)
        v.clock.advance(4)
        queries.clear()
        full = await feed.account(owner, v.clock.now)
        assert len(queries) <= 8  # all four detail reads and a refreshed history
        assert full["holdings"] and full["active"] and full["copies"] and full["currencies"]
        assert full == await wallet(v)
    finally:
        event.remove(engine, "before_cursor_execute", count)


async def test_valuation_probes_sections_only_after_a_waiting_reader_has_the_lock(venue):
    v = venue
    state = v.app.state
    owner = UUID((await wallet(v))["user"]["id"])
    async with state.db.session_factory() as db:
        exchange = Exchange(db, owner, v.clock, state.exchange_tape)
        row, now, _ = await exchange.synchronize()
        await exchange._place(row, order(), now)
        await db.flush()
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            frame = tasks.create_task(state.exchange_feed.account(owner, now))
            blocked = text("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                           "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
            while not await db.scalar(blocked):
                await asyncio.sleep(0.01)
            await db.commit()
    assert frame.result()["holdings"] and frame.result() == await wallet(v)


async def test_oco_limit_touch_without_depth_keeps_the_stop_and_original_limit(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    submitted = [await submit(v, order(oco=True, stop_price="106", limit_price="95", quantity="1"))
                 for _ in range(2)]
    tape.publish(1, 90, depth=1)
    await v.app.state.exchange_sweeper.sweep()
    at_limit = await wallet(v)
    [pending] = at_limit["active"]
    assert pending["id"] == submitted[1]["id"]
    assert "oco_leg" not in pending["plan"]
    tape.publish(2, 110, depth=1)
    await v.app.state.exchange_sweeper.sweep()
    result = await wallet(v)
    assert not result["active"] and Decimal(result["reserved"]) == 0
    purchases = [e for e in result["history"]["entries"] if e["kind"] == "BUY"]
    assert [e["plan"]["oco_leg"] for e in purchases] == ["stop", "limit"]
    for entry in result["history"]["entries"]:
        if entry.get("product") == "spot":
            assert Decimal(entry["limit_price"]) == 95
