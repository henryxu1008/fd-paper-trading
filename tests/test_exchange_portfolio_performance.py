"""Committed wallet projection and the query budget on existing accounts."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text

from fd_paper_trading.paper_exchange import inbox, portfolio, valuation
from fd_paper_trading.paper_exchange.ledger_projection import entry_record, realized_amount
from fd_paper_trading.paper_exchange.models import Entry, EquityPoint, Trade, Wallet
from fd_paper_trading.paper_exchange.service import Exchange
from test_exchange_stream_batches import capture
from test_paper_exchange import BASE, NOW, manage, order, submit, user, venue, wallet


async def test_parallel_http_portfolio_prelocks_with_session_and_keeps_private_response(venue, monkeypatch):
    v, state = venue, venue.app.state
    v.clock.freeze_access(monkeypatch)
    await submit(v, order())
    expected = await wallet(v)
    async with state.workspace_limits.placements:
        with capture(state) as sql:
            response = await asyncio.create_task(v.client.get(BASE + "/portfolio", headers=v.auth))
    assert response.status_code == 200 and response.json() == expected
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["content-type"] == "application/json"
    assert len(sql) == 3 and "JOIN exchange_holdings" in sql[1]
    assert "exchange_sessions" in sql[0] and "FOR SHARE SKIP LOCKED" in sql[0]
    assert not any("password_hash" in q for q in sql)
    assert "exchange_equity" in sql[1] and "exchange_messages" in sql[1]


@pytest.mark.parametrize("invested", [False, True])
async def test_prelocked_projection_has_a_bounded_sql_budget_and_releases_before_formatting(
    venue, invested, monkeypatch,
):
    v, state = venue, venue.app.state
    if invested:
        await submit(v, order())
    expected = await wallet(v)
    owner = UUID(expected.pop("user")["id"])
    async with state.db.session_factory() as db:
        exchange = Exchange(db, owner, v.clock)
        locked = await valuation.read_wallet(exchange)
        format_page = portfolio.history_page
        calls = []

        def checked(rows):
            calls.append(len(rows))
            assert not db.in_transaction()
            return format_page(rows)

        monkeypatch.setattr(portfolio, "history_page", checked)
        with capture(state) as sql:
            result = await portfolio.observed_portfolio(exchange, locked=locked)
        assert calls == [2 if invested else 1] and result == expected
        assert len(sql) == 2 and "JOIN exchange_holdings" in sql[0]
        assert "exchange_messages" in sql[0] and "exchange_equity" in sql[0]
        assert "FROM exchange_entries" in sql[1]
        assert "exchange_entries.intent" not in sql[1] and "exchange_trades.plan" not in sql[1]
        assert not any("FOR SHARE" in item or "FOR UPDATE" in item for item in sql)
        assert not any(isinstance(row, (Entry, Trade)) for row in db.identity_map.values())


async def test_multiple_spot_lots_share_a_probe_without_multiplying_history_or_inbox(venue):
    v, state = venue, venue.app.state
    peer = await user(v.client)
    await submit(v, order(symbol="LTCUSDT", quantity="2"), auth=peer)
    await submit(v, order(symbol="LTCUSDT", quantity="1"))
    await submit(v, order())
    await submit(v, order(symbol="ETHUSDT", quantity="0.1"))
    await submit(v, order(symbol="LTCUSDT", side="SELL", quantity="0.25", limit_price="99999"))
    cold = await wallet(v)
    with capture(state) as sql:
        warm = await wallet(v)
    assert cold == warm
    assert [h["symbol"] for h in warm["holdings"]] == ["BTCUSDT", "ETHUSDT", "LTCUSDT"]
    ltc = warm["holdings"][-1]
    assert float(ltc["quantity"]) == 1 and float(ltc["available"]) == .75
    assert len(warm["history"]["entries"]) == 5 and warm["inbox"]["unread"] == 3
    probe, = [q for q in sql if "exchange_holdings" in q]
    assert "JOIN exchange_holdings" in probe and "exchange_entries.xmin" in probe
    assert "row_number()" in probe and "exchange_messages" in probe
    other = await wallet(v, peer)
    assert len(other["holdings"]) == 1 and float(other["holdings"][0]["quantity"]) == 2


async def test_prefetch_never_substitutes_a_different_owner_or_session(venue):
    v, state = venue, venue.app.state
    other = await user(v.client)
    await submit(v, order())
    own, peer = await wallet(v), await wallet(v, other)
    owner, other_id = UUID(own.pop("user")["id"]), UUID(peer["user"]["id"])
    async with state.db.session_factory() as db:
        foreign = await valuation.read_wallet(Exchange(db, other_id, v.clock))
        assert await portfolio.observed_portfolio(Exchange(db, owner, v.clock), locked=foreign) == own
        detached = await valuation.read_wallet(Exchange(db, owner, v.clock))
    await submit(v, order())
    async with state.db.session_factory() as db:
        await db.execute(text("SELECT 1"))
        with capture(state) as sql:
            view = await portfolio.observed_portfolio(Exchange(db, owner, v.clock), locked=detached)
        assert "FOR SHARE" in sql[0]
        assert view["sequence"] == own["sequence"] + 1


async def test_portfolio_validates_top_51_versions_and_only_projects_changed_rows(venue, monkeypatch):
    v, state = venue, venue.app.state
    v.clock.freeze_access(monkeypatch)
    owner = UUID((await wallet(v))["user"]["id"])
    async with state.db.session_factory.begin() as db:
        account = await db.get(Wallet, owner, with_for_update=True)
        account.sequence = 100
        db.add_all(Entry(user_id=owner, sequence=i, occurred_at=NOW, kind="HOLD", amount=0,
                         balance=account.available, detail={"reason": "historical"})
                   for i in range(2, 101))

    async def page():
        response = await v.client.get(BASE + "/portfolio", headers=v.auth)
        response.raise_for_status()
        return response.json()["history"]

    first = await page()
    assert len(first["entries"]) == 50 and first["before"] == 51
    projected = []

    def track(entry, trade, net):
        projected.append(entry.sequence)
        return entry_record(entry, trade, net)

    monkeypatch.setattr(portfolio, "entry_record", track)
    with capture(state) as sql:
        assert await page() == first
    assert not projected
    probe, = [q for q in sql if "FROM exchange_entries" in q]
    assert "exchange_entries.xmin" in probe and "exchange_trades.xmin" in probe
    assert "LIMIT" in probe and "exchange_entries.detail" not in probe
    async with state.db.session_factory.begin() as db:
        repaired = await db.get(Entry, (owner, 86))
        repaired.detail = {"reason": "repair"}
        # Do not infer a dense page from the wallet's latest sequence.
        await db.delete(await db.get(Entry, (owner, 57)))
    with capture(state) as sql:
        changed = await page()
    assert projected == [86, 50] and changed["before"] == 50
    assert changed["entries"][14]["reason"] == "repair"
    assert any("sequence = ANY" in q for q in sql)
    assert changed == (await v.client.get(BASE + "/history", headers=v.auth)).json()
    projected.clear()
    await submit(v, order())
    appended = await page()
    assert projected == [101] and appended["before"] == 51
    assert appended["entries"][1:] == changed["entries"][:-1]
    assert appended == (await v.client.get(BASE + "/history", headers=v.auth)).json()


async def test_warm_history_rechecks_linked_trade_and_partitions_by_owner_reset_and_day(venue, monkeypatch):
    v, state = venue, venue.app.state
    await submit(v, order())
    pending = await submit(v, order(limit_price="100", post_only=True, quantity="0.02"))
    await submit(v, {"request_id": str(uuid4())}, f"/{pending['id']}/cancel")
    first = await wallet(v)
    owner = UUID(first["user"]["id"])
    async with state.db.session_factory.begin() as db:
        account = await db.get(Wallet, owner, with_for_update=True)
        cache = state.portfolio_history
        assert cache.prepare(account, NOW).previous
        assert not cache.prepare(Wallet(user_id=uuid4(), reset_at=account.reset_at), NOW).previous
        assert not cache.prepare(Wallet(user_id=owner, reset_at=account.reset_at+1), NOW).previous
        assert not cache.prepare(account, NOW+86400).previous
        trade = await db.get(Trade, UUID(pending["id"]))
        trade.created_at -= 30
    projected = []

    def track(entry, trade, net):
        projected.append(entry.kind)
        return entry_record(entry, trade, net)

    monkeypatch.setattr(portfolio, "entry_record", track)
    second = await wallet(v)
    assert projected == ["CANCEL", "HOLD"]
    assert first["sequence"] == second["sequence"]
    assert first["history"] != second["history"]
    assert second["history"] == (await v.client.get(BASE + "/history", headers=v.auth)).json()


async def test_legacy_close_and_repaired_partial_share_one_history_snapshot(venue, monkeypatch):
    v, state = venue, venue.app.state
    for _ in range(2):
        await submit(v, order())
    opened = await submit(v, order(product="futures", side="LONG", leverage=5, quantity="0.02"))
    owner = UUID((await wallet(v))["user"]["id"])  # Warm a page without settlements.
    close = f"/{opened['id']}/close"
    await submit(v, manage(quantity="0.007"), close)
    await submit(v, manage(), close)
    async with state.db.session_factory.begin() as db:
        partial = await db.scalar(select(Entry).where(Entry.user_id == owner, Entry.kind == "PARTIAL_CLOSE"))
        saved = {column.name: getattr(partial, column.name) for column in Entry.__table__.columns}
        await db.delete(partial)
        final = await db.scalar(select(Entry).where(Entry.user_id == owner, Entry.kind == "CLOSED"))
        final.detail = {key: value for key, value in final.detail.items() if key != "realized_pnl"}

    async def history():
        response = await v.client.get(BASE + "/history", headers=v.auth)
        response.raise_for_status()
        return response.json()

    before = await history()
    # The missing slice allows the legacy close to use the trade's total.
    assert before["entries"][0]["realized_pnl"] is not None
    load = portfolio._HistoryRead.load

    async def repair_after_probe(read, exchange):
        assert read.previous and read.versions is not None
        # The independent repair leaves the wallet, trade and CLOSED row
        # untouched, but changes the result of realized_amount() for CLOSED.
        async with state.db.session_factory.begin() as repair:
            repair.add(Entry(**saved))
        return await load(read, exchange)

    monkeypatch.setattr(portfolio._HistoryRead, "load", repair_after_probe)
    async with asyncio.timeout(10):
        response = await v.client.get(BASE + "/portfolio", headers=v.auth)
    response.raise_for_status()
    after = await history()
    assert after["entries"][1]["kind"] == "PARTIAL_CLOSE"
    assert after["entries"][0]["realized_pnl"] is None
    assert response.json()["history"] in (before, after)


async def test_ledger_projection_matches_full_entities_and_preserves_unknown_settlements(venue):
    v, state = venue, venue.app.state
    opened = await submit(v, order(product="futures", side="LONG", leverage=5, quantity="0.02"))
    close = f"/{opened['id']}/close"
    await submit(v, manage(quantity="0.007"), close)
    await submit(v, manage(), close)
    pending = await submit(v, order(limit_price="100", post_only=True, quantity="0.02"))
    await submit(v, {"request_id": str(uuid4())}, f"/{pending['id']}/cancel")
    view = await wallet(v)
    owner = UUID(view["user"]["id"])
    async with state.db.session_factory.begin() as db:
        old = await db.scalar(select(Entry).where(Entry.user_id == owner, Entry.kind == "CLOSED"))
        old.detail = {k: val for k, val in old.detail.items() if k != "realized_pnl"}
    # Re-read even if a legacy field changed without advancing the ledger.
    async with state.db.session_factory() as db:
        full = (await db.execute(
            select(Entry, Trade, realized_amount())
            .outerjoin(Trade, (Entry.user_id == Trade.user_id) & (Entry.trade_id == Trade.id))
            .where(Entry.user_id == owner).order_by(Entry.sequence.desc())
        )).all()
        expected = [entry_record(*row) for row in full]
        expected_badge = await inbox.summary(Exchange(db, owner, v.clock))
    assert next(row for row in expected if row["kind"] == "CLOSED")["realized_pnl"] is None
    view = await wallet(v)
    assert view["history"] == {"entries": expected, "before": None}
    assert view["inbox"] == expected_badge
    assert (await v.client.get(BASE + "/history", headers=v.auth)).json() == view["history"]
    try:
        assert await state.exchange_feed.account(owner, NOW, stream=True) == view
    finally:
        await state.exchange_feed.close()


@pytest.mark.parametrize("warm", [False, True])
async def test_reader_waiting_for_a_fill_sees_its_inventory_history_badge_and_one_hourly_observation(venue, warm):
    v, state = venue, venue.app.state
    if warm:
        for _ in range(3):
            await submit(v, order())
    before = await wallet(v)
    owner = UUID(before["user"]["id"])
    v.clock.advance(3600)
    async with state.db.session_factory() as db:
        writer = Exchange(db, owner, v.clock)
        account, now, _ = await writer.synchronize()
        await writer._place(account, order(quoted_at=v.clock.now), now)
        await db.flush()
        blocked = text("SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                       "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            readers = [group.create_task(wallet(v)) for _ in range(3)]
            while not await db.scalar(blocked):
                await asyncio.sleep(.01)
            await db.commit()
    for reader in readers:
        view = reader.result()
        assert view["sequence"] == before["sequence"] + 1 and view["holdings"][0]["symbol"] == "BTCUSDT"
        assert view["history"]["entries"][0]["sequence"] == view["sequence"]
        assert view["inbox"]["arrival"]["kind"] == view["history"]["entries"][0]["kind"] == "BUY"
    async with state.db.session_factory() as db:
        count = select(func.count()).select_from(EquityPoint).where(
            EquityPoint.user_id == owner, EquityPoint.hour == v.clock.now // 3600)
        assert await db.scalar(count) == 1


async def test_stream_sections_rebind_the_actual_owners_and_minute_without_rejoining_wallets(venue):
    v, state = venue, venue.app.state
    other = await user(v.client)
    await submit(v, order())
    await submit(v, order(symbol="LTCUSDT", quantity="1"), auth=other)
    first, second = await wallet(v), await wallet(v, other)
    owner, peer = UUID(first["user"]["id"]), UUID(second["user"]["id"])
    minute = NOW // 60 % 1440
    pref = dict(owner=str(owner), revision=0, categories=["trade"], quiet_start=minute+1, quiet_end=minute+2)
    (await v.client.put(BASE + "/messages/preferences", headers=v.auth, json=pref)).raise_for_status()
    feed = state.exchange_feed
    try:
        with capture(state) as sql:
            one, two = await feed._read_batch([(owner, NOW), (peer, NOW)])
            quiet, = await feed._read_batch([(owner, NOW+60)])
            later, = await feed._read_batch([(peer, NOW+60)])
        assert one["inbox"]["arrival"] and not quiet["inbox"]["arrival"]
        assert later["inbox"]["arrival"] and two == second
        assert one["holdings"] == first["holdings"]
        v.clock.advance(60)
        assert quiet == await wallet(v)
        assert later == await wallet(v, other)
        assert later["holdings"][0]["symbol"] == "LTCUSDT"
        reads = [s for s in sql if "FROM exchange_holdings" in s and "exchange_wallets" not in s]
        assert len(reads) == 3 and len(set(reads)) == 1
    finally:
        await feed.close()
