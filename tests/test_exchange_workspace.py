"""Exercise separate users against one real, isolated PostgreSQL practice venue."""
import asyncio
import json
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.api.routes import paper_exchange as routes
from fd_paper_trading.errors import APIError
from fd_paper_trading.paper_exchange import migrate, ops_cli
from fd_paper_trading.paper_exchange.workspace import Slots
from fd_paper_trading.persistence.base import init_db
from fd_paper_trading.rate_limit import RateLimiter
from test_exchange_review import report
from test_exchange_strategies import dca
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet


async def usage(v, headers):
    response = await v.client.get(BASE + "/workspace", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


async def test_parallel_users_own_separate_commands_wallets_plans_and_downloads(venue):
    v = venue
    assert (await v.client.get(BASE + "/workspace")).status_code == 401
    owners = [v.auth, await user(v.client), await user(v.client)]
    # Even the same command UUID is independent for each owner.
    shared_id = str(uuid4())

    async def activity(auth, symbol):
        first = await submit(v, order(symbol=symbol, request_id=shared_id, quantity="0.5" if symbol == "SOLUSDT" else "0.01"), auth=auth)
        strategy = await command(v, "/strategies", auth=auth, **dca(quoted_at=NOW))
        second = await submit(v, order(symbol=symbol, request_id=shared_id, quantity="0.5" if symbol == "SOLUSDT" else "0.01"), auth=auth)
        assert second["replayed"] and second["id"] == first["id"]
        return first["id"], strategy["id"]

    pairs = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    actions = await asyncio.gather(*(activity(auth, pair) for auth, pair in zip(owners, pairs)))
    assert len({order_id for order_id, _ in actions}) == 3

    async def check(i, auth):
        own, plan = actions[i]
        profile, state, ledger = await asyncio.gather(
            usage(v, auth), wallet(v, auth), report(v, "/history.csv", auth=auth),
        )
        orders = await report(v, "/orders.csv", auth=auth, source="manual")
        assert profile["owner_id"] == state["user"]["id"]
        assert profile["plans"] == {"used": 1, "limit": 10}
        assert [p["id"] for p in state["copies"]] == [plan]
        assert [h["symbol"] for h in state["holdings"]] == [pairs[i]]
        assert [r["id"] for r in ledger if r["kind"] == "BUY"] == [own]
        assert {r["copy_id"] for r in ledger if r["copy_id"]} == {plan}
        assert [r["id"] for r in orders] == [own]
        other, other_plan = actions[(i + 1) % len(owners)]
        assert not await report(v, "/orders.csv", auth=auth, order_id=other)
        receipt = await v.client.get(BASE + "/commands/" + shared_id, headers=auth)
        assert receipt.json()["result"]["id"] == own
        assert (await v.client.get(BASE + f"/strategies/{other_plan}/performance", headers=auth)).status_code == 404
        return profile["id"]

    spaces = await asyncio.gather(*(check(i, auth) for i, auth in enumerate(owners)))
    assert len(set(spaces)) == 3
    assert (await usage(v, v.auth))["id"] == spaces[0]
    # Paging the release ledger computes full totals. It shares the research
    # budget, but exhausting that pool leaves the peer's own query available.
    pool = v.app.state.workspace_limits.compute
    owner = UUID((await usage(v, v.auth))["owner_id"])
    with ExitStack() as stack:
        for _ in range(pool.per_owner):
            stack.enter_context(pool.claim(owner))
        for auth, (_, pid), expected in zip(owners, actions, (429, 200, 200)):
            response = await v.client.get(BASE + f"/strategies/{pid}/performance", headers=auth)
            assert response.status_code == expected


async def test_slow_streaming_export_holds_slot_through_disconnect_not_other_users_or_orders(venue, monkeypatch):
    v = venue
    other = await user(v.client)
    entered = asyncio.Event()
    original = routes.export_csv

    async def slow(*args):
        async for chunk in original(*args):
            yield chunk
            entered.set()
            await asyncio.Event().wait()

    await wallet(v)
    monkeypatch.setattr(routes, "export_csv", slow)
    download = asyncio.create_task(v.client.get(BASE + "/history.csv", headers=v.auth))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (await usage(v, v.auth))["resources"]["exports"]["used"] == 1
        assert (await usage(v, other))["resources"]["exports"]["used"] == 0
        for path in ("/orders.csv", "/review.csv"):
            denied = await v.client.get(BASE + path, headers=v.auth)
            assert denied.status_code == 429
            assert "content-disposition" not in denied.headers
        assert (await v.client.post(BASE + "/journal/export", json={}, headers=v.auth)).status_code == 429
        await asyncio.gather(report(v, "/orders.csv", auth=other), submit(v, order()))
    finally:
        download.cancel()
        await asyncio.gather(download, return_exceptions=True)
    assert (await usage(v, v.auth))["resources"]["exports"]["used"] == 0
    assert len(await report(v, "/orders.csv")) == 1


async def test_throttling_one_owner_does_not_throttle_the_other_or_receipt_lookup(venue):
    v = venue
    other = await user(v.client)
    state = v.app.state
    state.workspace_limits.export_rate = RateLimiter(rate=0.001, burst=1)
    state.exchange_limiter = RateLimiter(rate=0.001, burst=1)
    request = order()
    await submit(v, request)
    await report(v, "/history.csv")
    await submit(v, order(), status=429)
    assert (await v.client.get(BASE + "/orders.csv", headers=v.auth)).status_code == 429
    await submit(v, order(), auth=other)
    await report(v, "/orders.csv", auth=other)
    result = await v.client.get(BASE + "/commands/" + request["request_id"], headers=v.auth)
    assert result.status_code == 200 and result.json()["result"]["event"] == "BUY"


async def test_shielded_compute_is_charged_across_job_types_until_the_actual_task_finishes(venue):
    state = venue.app.state
    owner, peer = uuid4(), uuid4()
    pool = state.workspace_limits.compute
    workshop, lab = state.exchange_workshop, state.exchange_lab
    started, finish = asyncio.Event(), asyncio.Event()

    async def block():
        started.set()
        await finish.wait()

    first = asyncio.create_task(workshop.submit(owner, block))
    try:
        await asyncio.wait_for(started.wait(), 3)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pool.claim(owner):
            with pytest.raises(APIError, match="concurrency"):
                await lab.reads.submit(owner, asyncio.sleep, 0)
            assert pool.usage(owner)["used"] == 2
            await lab.reads.submit(peer, asyncio.sleep, 0)
    finally:
        finish.set()
        await workshop.drain()
    assert pool.usage(owner)["used"] == 0
    await lab.reads.submit(owner, asyncio.sleep, 0)


async def test_private_socket_limit_is_shared_across_tabs_released_on_close_and_not_global(venue):
    v = venue
    state = v.app.state
    first = UUID((await wallet(v))["user"]["id"])
    other = await user(v.client)
    second = (await wallet(v, auth=other))["user"]["id"]
    slots = state.workspace_limits.streams

    async def subscribe(auth):
        hello = {"type": "subscribe", "token": auth["Authorization"].split()[1] if auth else None}
        socket = SimpleNamespace(app=v.app, state=SimpleNamespace(), accept=AsyncMock(), close=AsyncMock(),
                                 receive_json=AsyncMock(return_value=hello), send_text=AsyncMock(),
                                 receive=AsyncMock(return_value={"type": "websocket.disconnect"}))
        await routes.stream(socket, "BTCUSDT")
        if socket.close.await_count:
            socket.send_text.assert_not_awaited()
            return socket.close.await_args.kwargs["code"]
        return json.loads(socket.send_text.await_args.args[0])

    with ExitStack() as stack:
        for _ in range(slots.per_owner):
            stack.enter_context(slots.claim(first))
        assert await subscribe(v.auth) == 4429
        assert (await subscribe(other))["account"]["user"]["id"] == second
        assert "account" not in await subscribe(None)
    assert (await subscribe(v.auth))["account"]["user"]["id"] == str(first)
    assert slots.usage(first)["used"] == 0


async def test_global_ceiling_releases_grants_on_failure_without_leaking_an_owner():
    pool = Slots(per_owner=1, total=2)
    a, b, c = uuid4(), uuid4(), uuid4()
    with pool.claim(a), pool.claim(b):
        with pytest.raises(APIError, match="Resource busy"):
            with pool.claim(c):
                pytest.fail("Should not acquire a slot")
    with pytest.raises(ValueError):
        with pool.claim(c):
            raise ValueError("worker failed")
    assert not pool._active


async def test_workspace_pin_survives_downgrade_reupgrade_and_is_checked_by_standby_and_worker(venue, monkeypatch):
    v = venue
    state = v.app.state
    db = state.db
    before = await usage(v, v.auth)
    async with db.engine.begin() as conn:
        expected = await conn.scalar(text("SELECT workspace_id FROM exchange_venue"))
        monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(uuid4()))
        with pytest.raises(RuntimeError, match="workspace mismatch"):
            await migrate.migrate(conn, db.exchange_source, "venue_651_operations")
        assert await migrate.current(conn) == migrate.HEAD
        monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(expected))
        await migrate.migrate(conn, db.exchange_source, "venue_651_operations")
        monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(uuid4()))
        with pytest.raises(RuntimeError, match="workspace mismatch"):
            await migrate.migrate(conn, db.exchange_source)
        assert await migrate.current(conn) == "venue_651_operations"
        monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(expected))
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT workspace_id FROM exchange_venue")) == expected
    monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(uuid4()))
    for check in (init_db(db), state.exchange_runtime.wait_for_leadership(),
                  ops_cli.worker(db, db.exchange_source, once=True)):
        with pytest.raises(RuntimeError, match="workspace mismatch"):
            await check
    assert not state.exchange_runtime.leader
    monkeypatch.setenv("FD_EXCHANGE_WORKSPACE_ID", str(expected))
    await init_db(db)
    await state.exchange_runtime.wait_for_leadership()
    try:
        assert (await usage(v, v.auth))["id"] == before["id"]
    finally:
        await state.exchange_runtime.stop()
