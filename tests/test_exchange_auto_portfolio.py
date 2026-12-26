"""Scheduled portfolio reads and automatic budget settlement with offline venue fixtures."""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange import access, venue_accounts, venue_orders, venue_plans
from fd_paper_trading.paper_exchange.order_history import OrderChange
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_client_transport import GrantExpired
from test_exchange_portfolio_risk import (
    PASSWORD, YES, account, authorize_plan, configure, desk, funded_source, page, post, prepare, secondary, signal,
    two, venue,
)


async def test_sweep_refreshes_manual_member_before_admitting_any_signal(account, configure, monkeypatch):
    v = account
    sibling = await two(v, configure, monkeypatch)
    source, _ = await authorize_plan(v, "strategy")
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now + 121)
    await signal(v, source)
    started, release = asyncio.Event(), asyncio.Event()

    async def wait_for_snapshot(*args, **kwargs):
        started.set()
        await asyncio.wait_for(release.wait(), 15)
        return sibling.read.return_value

    sibling.read.side_effect = wait_for_snapshot
    worker = asyncio.create_task(venue_plans.sweep(v.state))
    try:
        await asyncio.wait_for(started.wait(), 10)
        v.client_stub.place.assert_not_awaited()
        # An HTTP overview remains readable while a sibling waits on its transport.
        assert "stale" in (await page(v))["risk"]["reasons"]
    finally:
        release.set()
        result = await worker
    assert result == (2, 0)
    v.client_stub.place.assert_awaited_once()
    assert (await desk(v))["plans"][0]["status"] == "active"
    assert not (await page(v))["risk"]["reasons"]
    assert sibling.read.await_count == v.client_stub.read.await_count == 2
    await venue_plans.sweep(v.state)
    assert sibling.read.await_count == v.client_stub.read.await_count == 2


@pytest.mark.parametrize("incomplete", [False, True])
async def test_refresh_without_control_or_private_stream_and_failure_blocks_trades(
    account, configure, monkeypatch, incomplete,
):
    v = account
    sibling = await two(v, configure, monkeypatch, arm_second=False)
    source, _ = await authorize_plan(v, "strategy")
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now + 121)
    await signal(v, source)
    if incomplete:
        sibling.read.return_value["complete"] = False
    else:
        sibling.read.side_effect = VenueError("unavailable")
    assert await venue_plans.sweep(v.state) == (1, 0 if incomplete else 1)
    assert sibling.read.await_count == 2
    assert "stale" in (await page(v))["risk"]["reasons"]
    v.client_stub.place.assert_not_awaited()
    assert (await desk(v))["plans"][0]["status"] == "active"
    sibling.read.side_effect = None
    if incomplete:
        sibling.read.return_value["complete"] = True
        now += 60
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.place.assert_awaited_once()


@pytest.mark.parametrize("immediate", [False, True])
async def test_two_grants_share_refresh_and_a_recent_fill_invalidates_the_cache(
    account, configure, monkeypatch, immediate,
):
    v = account
    sibling = await two(v, configure, monkeypatch, max_daily="300", max_auto="200")
    source, _ = await authorize_plan(v)
    grant = dict(YES, source_id=str(source), request_id=str(uuid4()), budget="100")
    assert (await secondary(v, "plans", grant)).status_code == 200
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now + 60)
    assert await venue_plans.sweep(v.state) == (2, 0)
    assert sibling.read.await_count == v.client_stub.read.await_count == 2
    async with v.state.db.session_factory.begin() as db:
        other = next(a for a in venue_accounts.accounts(v.uid) if a.id == "second")
        await venue_accounts.invalidate_fill(db, other)
    if immediate:
        for stub, oid in ((v.client_stub, "42"), (sibling, "43")):
            stub.place.return_value = Snapshot("filled", oid, "0.001")
    await signal(v, source)
    assert await venue_plans.sweep(v.state) == (2, 0)
    assert sibling.read.await_count == 3 and v.client_stub.read.await_count == 2
    assert sibling.place.await_count + v.client_stub.place.await_count == (1 if immediate else 2)
    assert all(row["plans"][0]["status"] == "active" for row in (await page(v))["accounts"])


async def test_no_portfolio_poll_without_live_grants(account, configure, monkeypatch):
    v = account
    sibling = await two(v, configure, monkeypatch)
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now + 121)
    assert await venue_plans.sweep(v.state) == (2, 0)
    assert sibling.read.await_count == v.client_stub.read.await_count == 1


async def limited_plan(v):
    await prepare(v)
    source, pid = await funded_source(v, "strategy"), str(uuid4())
    grant = dict(YES, source_id=str(source), source_release=str(source), request_id=pid, budget="50")
    await post(v, "plans", grant)
    await signal(v, source)
    return source, "plans/" + pid + "/resume", dict(YES, source_release=str(source))


@pytest.mark.parametrize("age", [60, 61])
async def test_signal_lifetime_is_checked_even_after_a_fresh_portfolio_sync(account, monkeypatch, age):
    v = account
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    await limited_plan(v)
    now += age
    assert await venue_plans.sweep(v.state) == (1, 0 if age == 60 else 1)
    assert v.client_stub.read.await_count == 2
    plan = (await desk(v))["plans"][0]
    if age == 60:
        v.client_stub.place.assert_awaited_once()
        assert plan["status"] == "active" and Decimal(plan["used"]) == 50
    else:
        v.client_stub.place.assert_not_awaited()
        assert plan["status"] == "paused" and Decimal(plan["used"]) == 0


@pytest.mark.parametrize("cause", ["rollover", "expired"])
async def test_pre_send_refusal_releases_exactly_one_reservation(account, monkeypatch, cause):
    v = account
    source, resume, grant = await limited_plan(v)
    transmit = venue_orders.transmit

    async def rollover(db, state, a, order, *args, **kwargs):
        order.created_at -= 86400
        return await transmit(db, state, a, order, *args, **kwargs)

    with monkeypatch.context() as patch:
        if cause == "rollover":
            patch.setattr(venue_orders, "transmit", rollover)
        else:
            patch.setattr(v.client_stub.place, "side_effect", GrantExpired("permissions"))
        assert await venue_plans.sweep(v.state) == (1, 1)
        if cause == "rollover":
            v.client_stub.place.assert_not_awaited()
    data = await desk(v)
    assert data["orders"][0]["status"] == "rejected"
    assert data["plans"][0]["status"] == "paused" and Decimal(data["plans"][0]["used"]) == 0
    async with v.state.db.session_factory() as db:
        assert await db.scalar(select(OrderChange).where(
            OrderChange.owner == v.uid, OrderChange.operation == "not_sent", OrderChange.status == "rejected",
        ))
    if not data["armed"]:
        await post(v, "arm", YES)
    await post(v, resume, grant)
    v.client_stub.place.reset_mock()
    await venue_plans.sweep(v.state)
    v.client_stub.place.assert_not_awaited()
    await signal(v, source)
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.place.assert_awaited_once()
    assert Decimal((await desk(v))["plans"][0]["used"]) == 50


async def test_resume_repairs_only_legacy_not_sent_once(account, monkeypatch):
    v = account
    await prepare(v)
    source, path = await authorize_plan(v, "strategy")
    grant = dict(YES, source_release=str(source))
    await signal(v, source)
    # An exchange rejection is still a submitted instruction.
    v.client_stub.place.side_effect = VenueError("rejected")
    assert await venue_plans.sweep(v.state) == (1, 1)
    await post(v, path + "resume", grant)
    await signal(v, source)
    with monkeypatch.context() as patch:
        # Model the old writer, which persisted the refusal but left the debit.
        patch.setattr(venue_orders, "release_unsent", AsyncMock())
        patch.setattr(venue_orders, "_dispatch_check", AsyncMock(side_effect=VenueError("disabled")))
        assert await venue_plans.sweep(v.state) == (1, 1)
    assert Decimal((await desk(v))["plans"][0]["used"]) == 100
    for _ in range(2):
        await post(v, path + "resume", grant)
        assert Decimal((await desk(v))["plans"][0]["used"]) == 50
        await post(v, path + "pause", PASSWORD)
    v.client_stub.place.assert_awaited_once()


async def test_ambiguous_send_remains_charged_even_after_retry(account):
    v = account
    await limited_plan(v)
    v.client_stub.place.side_effect = VenueError("unavailable")
    assert await venue_plans.sweep(v.state) == (1, 1)
    data = await desk(v)
    assert data["orders"][0]["status"] == "unknown"
    assert Decimal(data["plans"][0]["used"]) == 50
    await venue_plans.sweep(v.state)
    assert Decimal((await desk(v))["plans"][0]["used"]) == 50
    v.client_stub.place.assert_awaited_once()
