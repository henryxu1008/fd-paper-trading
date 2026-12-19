"""Advanced orders exercise the same PostgreSQL lock, book, journal and replay as ordinary orders."""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.models import Wallet
from test_exchange_review import report
from test_exchange_risk import Samples
from test_paper_exchange import BASE, NOW, order, submit, user, venue, wallet


async def cancel(v, order_id):
    return await submit(v, {"request_id": str(uuid4())}, f"/{order_id}/cancel")


async def reconciled(v):
    from fd_paper_trading.paper_exchange.accounting import inspect_wallet

    owner = UUID((await wallet(v))["user"]["id"])
    async with v.app.state.db.session_factory() as db:
        result = await inspect_wallet(db, await db.get(Wallet, owner))
        assert result["ok"], result["issues"]


async def test_ioc_fok_and_maker_checks_share_current_depth(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100, depth=2)
    initial = await wallet(v)
    for fields, code in [
        (dict(time_in_force="FOK", quantity="3"), "fok_unfilled"),
        (dict(time_in_force="FOK", limit_price="100.99"), "fok_unfilled"),
        (dict(time_in_force="IOC", limit_price="100.99"), "no_depth"),
        (dict(post_only=True, limit_price="101"), "post_only_cross"),
    ]:
        result = await submit(v, order(**fields), status=409)
        assert result["error"]["code"] == code
    assert (await wallet(v))["history"] == initial["history"]
    assert (await submit(v, order(time_in_force="FOK", quantity="1", limit_price="101")))["event"] == "BUY"
    cmd = order(time_in_force="IOC", quantity="2", limit_price="101")
    result = await submit(v, cmd)
    assert Decimal(result["execution"]["quantity"]) == Decimal(result["execution"]["remaining"]) == 1
    assert not result["execution"]["resting"] and (await submit(v, cmd))["replayed"]
    # A displayed crossing is never maker-only, even if this wallet already consumed the depth.
    await submit(v, order(post_only=True, limit_price="101"), status=409)
    await submit(v, order(time_in_force="FOK"), status=409)
    state = await wallet(v)
    assert not state["active"] and Decimal(state["reserved"]) == 0
    assert Decimal(state["available"]) == Decimal("9797.798")
    item, = (await report(v, "/orders", status="PARTIAL"))["items"]
    assert item["id"] == result["id"] and item["plan"]["time_in_force"] == "IOC"
    assert Decimal(item["remaining"]) == 1
    await reconciled(v)


async def test_concurrent_fok_only_consumes_depth_once(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100, depth=1)
    await wallet(v)

    async def place():
        return await v.client.post(BASE + "/orders", headers=v.auth,
                                   json=order(time_in_force="FOK", quantity="1"))

    responses = await asyncio.gather(place(), place())
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert Decimal((await wallet(v))["holdings"][0]["quantity"]) == 1
    # Depth is isolated per practice wallet.
    other = await user(v.client)
    assert (await submit(v, order(time_in_force="FOK", quantity="1"), auth=other))["event"] == "BUY"
    await reconciled(v)


async def test_iceberg_replenishment_loses_priority_and_uses_one_slice_per_tick(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 110)
    first = await submit(v, order(limit_price="100", quantity="2.5", display_quantity="1"))
    second = await submit(v, order(limit_price="100", quantity="1", post_only=True))
    # Price has priority over arrival. A refreshed tip moves behind older orders at its price.
    higher = await submit(v, order(limit_price="101", quantity="1", post_only=True))
    tape.publish(1, 99, depth=2)
    await tape.settle()
    state = await wallet(v)
    pending = {row["id"]: row for row in state["active"]}
    assert higher["id"] not in pending and second["id"] in pending
    assert Decimal(pending[first["id"]]["quantity"]) == Decimal("1.5")
    tape.publish(2, 99, depth=1)
    await tape.settle()
    active, = (await wallet(v))["active"]
    assert active["id"] == first["id"] and Decimal(active["quantity"]) == Decimal("1.5")
    tape.publish(3, 98, depth=100)
    await tape.settle()
    await tape.settle()
    active, = (await wallet(v))["active"]
    assert Decimal(active["plan"]["visible_quantity"]) == Decimal("0.5")
    assert Decimal(active["collateral"]) == Decimal("50.05")
    await cancel(v, first["id"])
    row, = (await report(v, "/orders", status="CANCELLED"))["items"]
    assert Decimal(row["filled"]) == 2 and Decimal(row["remaining"]) == Decimal(".5")
    assert Decimal((await wallet(v))["reserved"]) == 0
    await reconciled(v)


async def test_iceberg_immediate_sell_holds_hidden_inventory_and_can_cancel(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    await submit(v, order(quantity="4"))
    await submit(v, order(side="SELL", limit_price="99", post_only=True), status=409)
    cmd = order(side="SELL", quantity="3", limit_price="99", display_quantity="1")
    first = await submit(v, cmd)
    assert first["id"] == first["execution"]["parent_id"]
    assert (await submit(v, cmd))["replayed"]
    state = await wallet(v)
    assert Decimal(state["holdings"][0]["available"]) == 1
    await submit(v, order(side="SELL", quantity="2"), status=400)
    await cancel(v, first["id"])
    assert Decimal((await wallet(v))["holdings"][0]["available"]) == 3
    await reconciled(v)


async def test_twap_slices_have_a_persistent_clock_and_no_gap_burst(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    cmd = order(quantity="3.000001", limit_price="101", twap_interval=5, twap_slices=3)
    first = await submit(v, cmd)
    assert first["execution"]["plan"]["released_slices"] == 1
    assert Decimal(first["execution"]["quantity"]) == 1
    v.clock.now += 60
    await tape.settle()
    assert (await wallet(v))["active"][0]["plan"]["released_slices"] == 1
    tape.publish(61, 99, depth=100)
    await tape.settle()
    await tape.settle()
    state = await wallet(v)
    active, = state["active"]
    assert active["plan"]["released_slices"] == 2 and active["plan"]["next_at"] == NOW + 66
    assert Decimal(active["quantity"]) == Decimal("1.000001")
    await reconciled(v)
    # Release occurs even if the scheduled sample does not cross the limit.
    tape.publish(66, 105)
    await tape.settle()
    item, = (await report(v, "/orders"))["items"]
    assert item["plan"]["released_slices"] == 3 and item["plan"]["next_at"] is None
    assert item["entries"][0]["plan"]["released_slices"] == 1
    tape.publish(67, 100)
    await tape.settle()
    item, = (await report(v, "/orders"))["items"]
    assert item["status"] == "FILLED" and Decimal(item["filled"]) == Decimal("3.000001")
    assert Decimal((await wallet(v))["reserved"]) == 0
    await reconciled(v)


async def test_queue_consumes_external_depth_once_across_same_price_orders(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100, depth=3)
    first, second = [await submit(v, order(limit_price="99", quantity="1", queue=True, post_only=True))
                     for _ in range(2)]
    assert Decimal(first["execution"]["plan"]["queue_ahead"]) == 3
    before = await wallet(v)
    tape.publish(1, 98, depth=2)
    await tape.settle()
    state = await wallet(v)
    assert state["history"] == before["history"]
    assert all(Decimal(row["plan"]["queue_ahead"]) == 1 for row in state["active"])
    await submit(v, order(time_in_force="FOK", quantity="1"), status=409)
    await cancel(v, first["id"])
    tape.publish(2, 97, depth=2)
    await tape.settle()
    row, = (await report(v, "/orders", status="FILLED"))["items"]
    assert row["id"] == second["id"] and Decimal(row["filled"]) == 1
    assert Decimal(row["price"]) == 98
    await reconciled(v)


async def test_empty_twap_rejoins_behind_resting_orders_and_oco_limit_obeys_price(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 99)
    timed = await submit(v, order(limit_price="100", quantity="2", twap_slices=2, twap_interval=4))
    tape.publish(1, 110)
    prior = await submit(v, order(limit_price="100", quantity="1", post_only=True))
    oco = await submit(v, order(limit_price="99", quantity="1", stop_price="115", oco=True))
    tape.publish(4, 98, depth=1)
    await tape.settle()
    pending = {row["id"]: row for row in (await wallet(v))["active"]}
    assert set(pending) == {timed["id"], oco["id"]}
    assert prior["id"] not in pending
    assert pending[timed["id"]]["plan"]["priority_at"] == NOW + 4
    tape.publish(5, 98, depth=1)
    await tape.settle()
    last, = (await wallet(v))["active"]
    assert last["id"] == oco["id"]
    await cancel(v, oco["id"])
    await reconciled(v)


async def test_synthetic_twap_replays_only_real_ticks_after_restart(venue):
    v = venue
    await submit(v, order(quantity="0.03", limit_price="200000", twap_slices=3, twap_interval=3))
    v.clock.now += DAY
    await v.app.state.exchange_sweeper.sweep()
    await v.app.state.exchange_sweeper.sweep()
    item, = (await report(v, "/orders"))["items"]
    fills = [e for e in item["entries"] if e["kind"] == "BUY"]
    assert [e["time"] for e in fills] == [NOW, NOW + 4, NOW + 8]
    assert fills[-1]["booked_at"] == v.clock.now
    assert not (await wallet(v))["active"]
    await reconciled(v)


async def test_invalid_combinations_are_atomic(venue):
    v = venue
    initial = await wallet(v)
    for invalid in [
        {"time_in_force": "GTC", "limit_price": None},
        {"time_in_force": "IOC", "post_only": True},
        {"time_in_force": "FOK", "display_quantity": "1"},
        {"twap_slices": 10}, {"twap_interval": 20},
        {"twap_slices": 1, "twap_interval": 5}, {"twap_slices": 100, "twap_interval": 1},
        {"display_quantity": "3"}, {"display_quantity": "0.01"},
        {"post_only": True, "stop_price": "200000"},
        {"queue": True, "display_quantity": "1"},
    ]:
        result = await submit(v, order(**({"quantity": "3", "limit_price": "100"} | invalid)), status=400)
        assert result["error"]["code"] == "invalid_execution"
    assert (await wallet(v))["history"] == initial["history"]
