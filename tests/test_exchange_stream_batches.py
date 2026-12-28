"""Offline fan-out regressions. All credentials, quotes and balances are local fixtures."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, event, insert, update

from fd_paper_trading.api.routes import paper_exchange as routes
from fd_paper_trading.auth.dependencies import jwt_identity
from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import access
from fd_paper_trading.paper_exchange.models import Entry, EquityPoint, Message, Wallet
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.persistence.models import User
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet


@contextmanager
def capture(state):
    queries = []
    engine = state.db.engine.sync_engine

    def collect(_conn, _cursor, statement, *_):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", collect)
    try:
        yield queries
    finally:
        event.remove(engine, "before_cursor_execute", collect)


async def seed(state, count):
    ids = [(uuid4(), uuid4()) for _ in range(count)]
    now = access.now()
    async with state.db.session_factory.begin() as db:
        await db.execute(insert(User), [
            dict(id=uid, email=f"{uid.hex}@local.invalid", password_hash="fixture") for uid, _ in ids
        ])
        await db.execute(insert(Wallet), [dict(user_id=uid, sequence=1, available=10000) for uid, _ in ids])
        await db.execute(insert(Entry), [
            dict(user_id=uid, sequence=1, amount=10000, balance=10000, occurred_at=NOW,
                 kind="GRANT", detail={"booked_at": NOW}) for uid, _ in ids
        ])
        await db.execute(insert(EquityPoint), [
            dict(user_id=uid, hour=NOW // 3600, at=NOW, equity=10000, pnl=0) for uid, _ in ids
        ])
        await db.execute(insert(Message), [
            dict(user_id=uid, kind="FILL", category="trade", occurred_at=NOW,
                 detail={"symbol": str(uid)}) for uid, _ in ids
        ])
        await db.execute(insert(access.Login), [
            dict(id=sid, user_id=uid, device="offline", instance=state.exchange_instance,
                 created_at=now, expires_at=now+3600, last_seen=now) for uid, sid in ids
        ])
    return ids


async def test_500_private_reads_preserve_owner_and_batch_query_budgets(venue):
    state = venue.app.state
    feed = state.exchange_feed
    ids = await seed(state, 500)
    try:
        with capture(state) as cold:
            pages = await asyncio.gather(*(feed.account(uid, NOW, stream=True) for uid, _ in ids))
            assert all(await asyncio.gather(*(feed.granted(uid, sid) for uid, sid in ids)))
        for page, (uid, _) in zip(pages, ids, strict=True):
            assert page["user"]["id"] == page["inbox"]["arrival"]["symbol"] == str(uid)
            assert page["history"]["entries"][0]["kind"] == "GRANT"
        assert len(cold) < 125
        assert not any("FOR SHARE" in q or "password_hash" in q for q in cold)
        with capture(state) as warm:
            pages = await asyncio.gather(*(feed.account(uid, NOW+2, stream=True) for uid, _ in ids))
            assert all(await asyncio.gather(*(feed.granted(uid, sid) for uid, sid in ids)))
        assert len(warm) < 100
        assert not any("FROM exchange_messages" in q or "FROM exchange_entries" in q for q in warm)
        assert all(p["time"] == NOW+2 for p in pages)
        print(f"500 private wallets + grants: {len(cold)} cold / {len(warm)} warm SQL")
    finally:
        await feed.close()


async def test_cold_batch_all_sections_history_limits_and_inbox_filters(venue):
    v = venue
    feed = v.app.state.exchange_feed
    other = await user(v.client)
    await submit(v, order())
    await submit(v, order(limit_price="12000"))
    await submit(v, order(product="futures", side="LONG", leverage=5))
    await submit(v, order(product="options", side="CALL", duration=60))
    await command(v, "/copies", leader="kai", budget="1000", quoted_at=NOW)
    await command(v, "/assets", operation="convert", from_asset="USDT", to_asset="EUR",
                  amount="100", quoted_at=NOW)
    await submit(v, order(), auth=other)
    one, two = await wallet(v), await wallet(v, other)
    owner, peer = (UUID(item["user"]["id"]) for item in (one, two))
    body = dict(owner=str(owner), revision=0, categories=[], quiet_start=None, quiet_end=None)
    (await v.client.put(BASE + "/messages/preferences", headers=v.auth, json=body)).raise_for_status()
    one = await wallet(v)
    assert not one["inbox"]["arrival"] and two["inbox"]["arrival"]
    try:
        # Batching cannot lose caller order or cross a time boundary.
        with capture(v.app.state) as sql:
            assert await feed._read_batch([(peer, NOW), (owner, NOW), (peer, NOW)]) == [two, one, two]
        assert len(sql) <= 8
        async with v.app.state.db.session_factory.begin() as db:
            await db.execute(insert(Entry), [
                dict(user_id=peer, sequence=i, amount=0, balance=two["available"],
                     occurred_at=NOW, kind="DEPOSIT", detail={"booked_at": NOW}) for i in range(3, 58)
            ])
            await db.execute(update(Wallet).where(Wallet.user_id == peer).values(sequence=57))
        current, other_page = await feed._read_batch([(owner, NOW), (peer, NOW+2)])
        assert current == one
        assert other_page["time"] == NOW+2
        assert [e["sequence"] for e in other_page["history"]["entries"]] == list(range(57, 7, -1))
        assert other_page["history"]["before"] == 8
    finally:
        await feed.close()


async def test_invalid_history_is_isolated_and_does_not_cache_a_failed_projection(venue):
    state = venue.app.state
    feed = state.exchange_feed
    (bad, _), (good, _) = await seed(state, 2)
    try:
        async with state.db.session_factory.begin() as db:
            await db.execute(update(Entry).where(Entry.user_id == bad).values(detail=["malformed"]))
        failed, valid = await asyncio.gather(feed.account(bad, NOW, stream=True),
                                             feed.account(good, NOW, stream=True), return_exceptions=True)
        assert isinstance(failed, ValueError)
        assert valid["user"]["id"] == str(good)
        async with state.db.session_factory.begin() as db:
            await db.execute(update(Entry).where(Entry.user_id == bad).values(detail={"booked_at": NOW}))
        result = await feed.account(bad, NOW, stream=True)
        assert result["user"]["id"] == str(bad) and result["history"]["entries"][0]["kind"] == "GRANT"
    finally:
        await feed.close()


async def test_reader_never_waits_for_uncommitted_writer_and_eviction_reloads_same_second(venue):
    v = venue
    state = v.app.state
    feed = state.exchange_feed
    before = await wallet(v)
    owner = UUID(before["user"]["id"])
    try:
        async with state.db.session_factory() as db:
            exchange = Exchange(db, owner, v.clock, state.exchange_tape)
            row, now, _ = await exchange.synchronize()
            await exchange._place(row, order(), now)
            await db.flush()
            with capture(state) as sql:
                assert await asyncio.wait_for(feed.account(owner, now, stream=True), timeout=5) == before
            assert not any("FOR SHARE" in q or "FOR UPDATE" in q for q in sql)
            await db.commit()
        feed.invalidate(owner)
        latest = await feed.account(owner, now, stream=True)
        assert latest["holdings"] and latest == await wallet(v)
        await submit(v, order())
        feed.invalidate()
        assert await feed.account(owner, now, stream=True) == await wallet(v)
    finally:
        await feed.close()


async def test_grants_are_matched_per_pair_and_revocation_is_not_cached(venue, monkeypatch):
    state = venue.app.state
    feed = state.exchange_feed
    clock = venue.clock.freeze_access(monkeypatch)
    identities = await seed(state, 5)
    (one, sid), (two, second), (inactive, _), (_, expired), (_, stale) = identities
    try:
        async with state.db.session_factory.begin() as db:
            await db.execute(update(User).where(User.id == inactive).values(is_active=False))
            await db.execute(update(access.Login).where(access.Login.id == expired).values(expires_at=clock()))
            await db.execute(update(access.Login).where(access.Login.id == stale).values(instance=uuid4()))
        request = identities + [(one, second), (two, sid), (one, sid)]
        assert await asyncio.gather(*(feed.granted(*k) for k in request)) == [
            True, True, False, False, False, False, False, True,
        ]
        clock.advance(61)
        with capture(state) as sql:
            assert await feed.granted(one, sid)
        assert len(sql) == 3 and "UPDATE exchange_sessions" in sql[1]
        async with state.db.session_factory.begin() as db:
            await db.execute(delete(access.Login).where(access.Login.id == sid))
        assert not await feed.granted(one, sid)
        state.exchange_replica = True
        with capture(state) as sql:
            assert await feed.granted(two, second)
            await feed.account(two, NOW + 3600, stream=True)
            with pytest.raises(APIError, match="Initialize this wallet"):
                await feed.account(uuid4(), NOW, stream=True)
        assert not any(q.startswith(("INSERT", "UPDATE")) or "FOR SHARE" in q for q in sql)
    finally:
        await feed.close()


async def test_replica_before_enrollment_retries_after_primary_portfolio(venue):
    state = venue.app.state
    token = venue.auth["Authorization"].split()[1]
    owner, _ = jwt_identity(token, state.exchange_instance)
    state.exchange_replica = True

    async def subscribe():
        socket = SimpleNamespace(app=venue.app, state=SimpleNamespace(), accept=AsyncMock(),
                                 close=AsyncMock(), send_text=AsyncMock(),
                                 receive_json=AsyncMock(return_value={"type": "subscribe", "token": token}),
                                 receive=AsyncMock(return_value={"type": "websocket.disconnect"}))
        await routes.stream(socket)
        return socket

    try:
        first = await subscribe()
        first.close.assert_awaited_once_with(code=1013)
        first.send_text.assert_not_awaited()
        async with state.db.session_factory() as db:
            assert await db.get(Wallet, owner) is None
        state.exchange_replica = False
        await wallet(venue)
        state.exchange_replica = True
        second = await subscribe()
        second.close.assert_not_awaited()
        second.send_text.assert_awaited_once()
    finally:
        await state.exchange_feed.close()


@pytest.mark.parametrize(("lose_lease", "expected"), [(False, 4401), (True, 1013)])
async def test_socket_rechecks_before_sending_first_private_frame(venue, monkeypatch, lose_lease, expected):
    state = venue.app.state
    token = venue.auth["Authorization"].split()[1]
    owner, sid = jwt_identity(token, state.exchange_instance)
    await wallet(venue)
    socket = SimpleNamespace(app=venue.app, state=SimpleNamespace(), accept=AsyncMock(),
                             close=AsyncMock(), send_text=AsyncMock(),
                             receive_json=AsyncMock(return_value={"type": "subscribe", "token": token}))
    original = state.exchange_feed.account

    async def interleaved(*args, **kwargs):
        data = await original(*args, **kwargs)
        if lose_lease:
            monkeypatch.setattr(state, "exchange_runtime", SimpleNamespace(leader=False, scheduler=True))
        else:
            async with state.db.session_factory.begin() as db:
                await db.execute(delete(access.Login).where(access.Login.id == sid))
        return data

    monkeypatch.setattr(state.exchange_feed, "account", interleaved)
    try:
        await routes.stream(socket)
        socket.send_text.assert_not_awaited()
        socket.close.assert_awaited_once_with(code=expected)
        assert state.workspace_limits.streams.usage(owner)["used"] == 0
    finally:
        await state.exchange_feed.close()


@pytest.mark.parametrize("closed", [True, False])
async def test_replica_transport_lost_during_send_releases_both_slots_without_delivery(venue, monkeypatch, closed):
    state = venue.app.state
    token = venue.auth["Authorization"].split()[1]
    owner, _ = jwt_identity(token, state.exchange_instance)
    await wallet(venue)
    bus = SimpleNamespace(reserve=AsyncMock(return_value=("control", 1)), release=AsyncMock(), delivered=Mock())
    monkeypatch.setattr(state, "replication", bus, raising=False)
    monkeypatch.setattr(state, "exchange_replica", True, raising=False)
    monkeypatch.setattr(state.exchange_feed, "granted", AsyncMock(return_value=True))
    error = RuntimeError(f"unable to perform operation on <TCPTransport closed={closed} "
                         "reading=False 0x3c93f710>; the handler is closed")
    socket = SimpleNamespace(app=venue.app, state=SimpleNamespace(), accept=AsyncMock(), close=AsyncMock(),
                             send_text=AsyncMock(side_effect=error), receive=AsyncMock(),
                             receive_json=AsyncMock(return_value={"type": "subscribe", "token": token}))
    try:
        if closed:
            await routes.stream(socket)
        else:
            with pytest.raises(RuntimeError) as caught:
                await routes.stream(socket)
            assert caught.value is error
        socket.send_text.assert_awaited_once()
        socket.receive.assert_not_awaited()
        socket.close.assert_not_awaited()
        bus.delivered.assert_not_called()
        bus.release.assert_awaited_once_with("control", 1, owner)
        assert state.workspace_limits.streams.usage(owner)["used"] == 0
    finally:
        await state.exchange_feed.close()
