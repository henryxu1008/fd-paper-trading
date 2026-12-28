"""Atomic edits go through the same authenticated and settled wallet as a new order."""
import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest

from test_exchange_advanced import reconciled
from test_exchange_discipline import get, save
from test_exchange_risk import Samples
from test_paper_exchange import BASE, NOW, manage, order, submit, user, venue, wallet


def edit(**fields):
    return manage(**(dict(expected_quantity="2.00000000", expected_limit_price="95.000000000000",
                          quantity="1", limit_price="95") | fields))


async def open_limit(v, **fields):
    tape = Samples(v)
    tape.publish(0, 100)
    row = await submit(v, order(quantity="2", limit_price="95", **fields))
    return tape, row, f"/{row['id']}/replace"


async def test_replace_requeues_and_returns_one_immutable_receipt_and_linked_history(venue):
    v = venue
    _, old, path = await open_limit(v, queue=True, post_only=True)
    peer = await submit(v, order(quantity="3", limit_price="95"))
    payload = edit()
    new = await submit(v, payload, path)
    assert new["id"] not in {old["id"], peer["id"]}
    assert new["event"] == "HOLD" and new["execution"]["replaces_order_id"] == old["id"]
    assert new["execution"]["plan"]["queue"] and new["execution"]["plan"]["post_only"]
    assert await submit(v, payload, path) == dict(new, replayed=True)
    conflict = await submit(v, dict(payload, quantity="3"), path, status=409)
    assert conflict["error"]["code"] == "idempotency_conflict"
    lookup = await v.client.get(BASE + "/commands/" + payload["request_id"], headers=v.auth)
    assert lookup.json()["result"] == dict(new, replayed=True)
    book = await wallet(v)
    assert all(item["replaceable"] for item in book["active"])
    assert [r["id"] for r in book["matching"]["BTCUSDT"]["queue"]] == [peer["id"], new["id"]]
    hold, cancel, *_ = book["history"]["entries"]
    assert hold["request_id"] == payload["request_id"] and cancel["request_id"] is None
    assert cancel["replaced_by_order_id"] == new["id"] and cancel["reason"] == "replaced"
    assert book["sequence"] == 5 and (await get(v))["orders"] == 3
    await reconciled(v)


@pytest.mark.parametrize(("changes", "status", "code"), [
    (dict(quantity="2"), 409, "order_unchanged"),
    (dict(expected_quantity="3"), 409, "order_changed"),
    (dict(expected_limit_price="94"), 409, "order_changed"),
    (dict(quoted_at=NOW - 17), 409, "stale_price"),
    (dict(quantity="1000"), 400, "insufficient_usdt"),
    (dict(limit_price="101"), 409, "post_only_cross"),
    (dict(limit_price="0"), 400, "invalid_limit"),
    (dict(quantity="0"), 400, "invalid_quantity"),
])
async def test_rejected_edit_leaves_reservation_and_request_available(venue, changes, status, code):
    _, old, path = await open_limit(venue, post_only=True)
    before = await wallet(venue)
    payload = edit()
    failed = await submit(venue, payload | changes, path, status=status)
    assert failed["error"]["code"] == code
    snapshot = await wallet(venue)
    for key in ("available", "reserved", "history", "active", "sequence"):
        assert snapshot[key] == before[key]
    assert (await submit(venue, payload, path))["id"] != old["id"]


async def test_replace_is_owner_scoped_and_cannot_skip_order_limit(venue):
    other = await user(venue.client)
    _, _, path = await open_limit(venue)
    payload = edit()
    missing = await submit(venue, payload, path, auth=other, status=409)
    assert missing["error"]["code"] == "order_changed"
    await save(venue, max_orders=1)
    limited = await submit(venue, payload, path, status=409)
    assert limited["error"]["code"] == "discipline_orders"
    assert (await wallet(venue))["sequence"] == 2


@pytest.mark.parametrize("terms", [
    {"time_in_force": "IOC"}, {"stop_price": "98"}, {"take_profit": "120"},
    {"oco": True}, {"display_quantity": "0.1"}, {"twap_slices": 2}, {"unknown": True},
])
def test_only_supported_plans_advertise_editing(terms):
    from fd_paper_trading.paper_exchange.advanced import replaceable
    from fd_paper_trading.paper_exchange.models import Trade

    trade = Trade(product="spot", status="PENDING", limit_price=Decimal("100"), plan=terms)
    assert not replaceable(trade)


async def test_no_conversion_of_iceberg_into_unprotected_limit(venue):
    _, _, path = await open_limit(venue, display_quantity="1")
    assert not (await wallet(venue))["active"][0]["replaceable"]
    assert (await submit(venue, edit(), path, status=409))["error"]["code"] == "replace_unsupported"
    assert (await wallet(venue))["sequence"] == 2


@pytest.mark.parametrize("depth", [1, 2])
async def test_settle_before_edit_and_reject_outdated_remainder(venue, depth):
    tape, _, path = await open_limit(venue)
    tape.publish(1, 94, depth=depth)
    payload = edit()
    assert (await submit(venue, payload, path, status=409))["error"]["code"] == "order_changed"
    state = await wallet(venue)
    assert Decimal(state["holdings"][0]["quantity"]) == depth and state["sequence"] == 3
    if depth == 1:
        new = await submit(venue, edit(expected_quantity="1", limit_price="90"), path)
        assert new["event"] == "HOLD"
    await reconciled(venue)


async def test_edit_sell_reuses_original_lock_and_rolls_back_if_insufficient(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 100)
    await submit(v, order(quantity="2"))
    pending = await submit(v, order(quantity="2", side="SELL", limit_price="110"))
    path = f"/{pending['id']}/replace"
    payload = edit(expected_limit_price="110", limit_price="111")
    await submit(v, payload | {"quantity": "3"}, path, status=400)
    assert (await wallet(v))["active"][0]["id"] == pending["id"]
    await submit(v, payload, path)
    await submit(v, order(side="SELL", quantity="1"))
    await reconciled(v)


async def test_replace_partial_taker_returns_cancellable_parent(venue):
    tape, old, path = await open_limit(venue)
    tape.publish(1, 100, depth=1)
    new = await submit(venue, edit(limit_price="101", quantity="2"), path)
    assert new["execution"]["replaces_order_id"] == old["id"]
    assert new["id"] == new["execution"]["parent_id"]
    await submit(venue, {"request_id": str(uuid4())}, f"/{new['id']}/cancel")
    assert not (await wallet(venue))["active"]
    await reconciled(venue)


async def test_cancel_racing_two_edits_commits_a_single_winner(venue):
    _, old, path = await open_limit(venue)
    cancel = f"/{old['id']}/cancel"
    requests = [(edit(), path), (edit(limit_price="93"), path), ({"request_id": str(uuid4())}, cancel)]
    responses = await asyncio.gather(*(venue.client.post(BASE + "/orders" + url, headers=venue.auth, json=data)
                                       for data, url in requests))
    assert sorted(r.status_code for r in responses) == [200, 409, 409]
    state = await wallet(venue)
    assert len(state["active"]) <= 1
    assert sum(row["kind"] == "CANCEL" for row in state["history"]["entries"]) == 1
    await reconciled(venue)
