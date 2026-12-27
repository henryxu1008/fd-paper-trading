"""Exercise the commit boundaries between signal reservation and the mock transport."""
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange import access, venue_orders, venue_plans, venue_risk
from fd_paper_trading.paper_exchange.order_history import OrderChange
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_control import Plan, VenueOrder
from test_exchange_venue_accounts import balance, configure
from test_exchange_order_center import read
from test_exchange_venue_execution import account, armed, authorize_plan, desk, post, signal, sync_fills
from test_paper_exchange import command, venue

pytestmark = pytest.mark.exchange_replay


async def assert_refused(v, *, used=0, status="paused"):
    async with v.state.db.session_factory() as db:
        plan = (await db.scalars(select(Plan).where(Plan.owner == v.uid))).one()
        assert plan.status == status and plan.used == used
        order = (await db.scalars(select(VenueOrder).where(
            VenueOrder.owner == v.uid, VenueOrder.status == "rejected",
        ))).one()
        assert order.routing["signal_sequence"] == plan.cursor
        assert order.routing["budget_released"] and not order.venue_order_id
        receipt = (await db.scalars(select(OrderChange).where(
            OrderChange.owner == v.uid, OrderChange.reference == str(order.request_id),
            OrderChange.operation == "not_sent",
        ))).one()
        assert receipt.status == "rejected"
    info = (await read(v, "/live/" + str(order.request_id)))["diagnostics"]
    steps = {s["stage"]: s["state"] for s in info["steps"]}
    assert steps["submission"] == steps["risk"] == "blocked"
    assert "receipt" not in steps and info["next"] == "review_risk"
    assert info["reason"] in ("unconfirmed", "disabled", "conflict", "stale")
    [grant] = (await desk(v))["plans"]
    if status == "active":
        assert grant["blocked"] is None
    else:
        assert grant["blocked"]["reason"] == info["reason"]


async def test_withdrawal_after_reservation_preserves_original_inventory(armed, monkeypatch):
    v = armed
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    data["balances"].append(balance("BTC", "1", "50000"))
    data["movements"] = [dict(id="in", kind="transfer", at=now, asset="BTC", amount="1")]
    await post(v, "sync")
    await post(v, "sync")
    source, _ = await authorize_plan(v)
    await signal(v, source)
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    assert await venue_plans.sweep(v.state) == (1, 0)
    await sync_fills(v, total="1.001")
    await signal(v, source, side="SELL")
    check = venue_orders._dispatch_check

    async def withdraw(*args, **kwargs):
        nonlocal now
        now += 1
        data["balances"][1] = balance("BTC", "1", "50000")
        data["movements"].append(dict(id="out", kind="transfer", at=now, asset="BTC", amount="-0.001"))
        await post(v, "sync")
        current = await desk(v)
        assert current["matched"]
        assert Decimal(next(b["total"] for b in current["balances"] if b["asset"] == "BTC")) == 1
        return await check(*args, **kwargs)

    monkeypatch.setattr(venue_orders, "_dispatch_check", withdraw)
    v.client_stub.place.return_value = Snapshot("open", "43", "0")
    assert await venue_plans.sweep(v.state) == (1, 1)
    v.client_stub.place.assert_awaited_once()
    await assert_refused(v, used=50)
    assert await venue_plans.sweep(v.state) == (1, 0)
    await assert_refused(v, used=50)


@pytest.mark.parametrize("origin", ["copy", "bot", "strategy"])
@pytest.mark.parametrize("operation", ["pause", "stop"])
async def test_source_revoked_after_reservation(armed, monkeypatch, origin, operation):
    v = armed
    source, _ = await authorize_plan(v, origin)
    await signal(v, source)
    check = venue_orders._dispatch_check

    async def revoke(*args, **kwargs):
        await command(v, "/copies/" + str(source), operation=operation)
        return await check(*args, **kwargs)

    monkeypatch.setattr(venue_orders, "_dispatch_check", revoke)
    assert await venue_plans.sweep(v.state) == (1, 1)
    v.client_stub.place.assert_not_awaited()
    await assert_refused(v)


async def test_superseded_intent_cannot_pause_new_grant(armed, monkeypatch):
    v = armed
    source, path = await authorize_plan(v, "bot")
    await signal(v, source)
    check = venue_orders._dispatch_check
    grant = uuid4()

    async def supersede(*args, **kwargs):
        async with v.state.db.session_factory.begin() as db:
            plan = await db.get(Plan, UUID(path.split("/")[1]))
            plan.grant_id = grant
        return await check(*args, **kwargs)

    monkeypatch.setattr(venue_orders, "_dispatch_check", supersede)
    assert await venue_plans.sweep(v.state) == (1, 1)
    v.client_stub.place.assert_not_awaited()
    await assert_refused(v, status="active")


@pytest.mark.parametrize("age,sample_age,delay", [(59, 59, 1), (59, 59, 3), (60, 0, 1), (0, 60, 1)])
async def test_signal_lifetime_at_last_commit(armed, monkeypatch, age, sample_age, delay):
    v = armed
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    source, _ = await authorize_plan(v, "strategy")
    await signal(v, source, age=age, sample_age=sample_age)
    admit = venue_risk.admit
    delayed = False

    async def delay_commit(db, *args, **kwargs):
        result = await admit(db, *args, **kwargs)
        if kwargs.get("dispatch"):
            original = db.commit

            async def commit():
                nonlocal now, delayed
                await original()
                now += delay
                delayed = True
                monkeypatch.setattr(db, "commit", original)

            monkeypatch.setattr(db, "commit", commit)
        return result

    monkeypatch.setattr(venue_risk, "admit", delay_commit)
    counts = await venue_plans.sweep(v.state)
    assert delayed
    if max(age, sample_age) + delay <= 60:
        assert counts == (1, 0)
        v.client_stub.place.assert_awaited_once()
    else:
        assert counts == (1, 1)
        v.client_stub.place.assert_not_awaited()
        await assert_refused(v)


async def test_signal_can_expire_during_final_configuration_read(armed, monkeypatch):
    v = armed
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    source, _ = await authorize_plan(v, "bot")
    await signal(v, source, age=60, sample_age=59)
    check, target = venue_orders._dispatch_check, venue_orders.target
    delayed = False

    def reload(*args):
        nonlocal now, delayed
        now += 1
        delayed = True
        return target(*args)

    async def after_commit(*args, **kwargs):
        original = await check(*args, **kwargs)
        monkeypatch.setattr(venue_orders, "target", reload)
        return original

    monkeypatch.setattr(venue_orders, "_dispatch_check", after_commit)
    assert await venue_plans.sweep(v.state) == (1, 1)
    assert delayed
    v.client_stub.place.assert_not_awaited()
    await assert_refused(v)
