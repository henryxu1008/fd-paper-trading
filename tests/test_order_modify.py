"""Order amend (PATCH) and account bulk-cancel (DELETE)."""

from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from fd_paper_trading.execution import OrderRejected
from fd_paper_trading.persistence.models import Account, Order


def _dec(v) -> Decimal:
    return Decimal(str(v))


async def _resting_limit(client, auth_headers, create_account, place_order, price="1.00", qty="10"):
    h = await auth_headers("alice@example.com")
    acct = (await create_account(h, starting_balance=Decimal("100000"))).json()
    aid = acct["id"]
    r = await place_order(
        h, aid, symbol="AAPL", side="BUY", order_type="LIMIT", quantity=qty, limit_price=price
    )
    assert r.status_code == 202, r.text
    order = r.json()
    assert order["status"] == "OPEN"
    return h, aid, order


async def test_amend_price_keeps_quantity(client, auth_headers, create_account, place_order):
    h, aid, order = await _resting_limit(client, auth_headers, create_account, place_order)
    oid = order["id"]

    r = await client.patch(
        f"/api/v1/orders/{oid}", json={"limit_price": "2.00"}, headers=h
    )
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["status"] == "OPEN"
    assert _dec(new["limit_price"]) == Decimal("2.00")
    assert _dec(new["quantity"]) == Decimal("10")  # carried over
    assert new["replaces_order_id"] == oid

    # Original is now CANCELLED, and the book holds only the replacement.
    old = (await client.get(f"/api/v1/orders/{oid}", headers=h)).json()
    assert old["status"] == "CANCELLED"
    book = (await client.get(f"/api/v1/accounts/{aid}/orders?status=OPEN", headers=h)).json()
    assert [o["id"] for o in book] == [new["id"]]


async def test_amend_quantity_keeps_price(client, auth_headers, create_account, place_order):
    h, aid, order = await _resting_limit(client, auth_headers, create_account, place_order)
    r = await client.patch(f"/api/v1/orders/{order['id']}", json={"quantity": "5"}, headers=h)
    assert r.status_code == 200, r.text
    new = r.json()
    assert _dec(new["quantity"]) == Decimal("5")
    assert _dec(new["limit_price"]) == Decimal("1.00")


async def test_amend_refused_for_non_resting_order(client, auth_headers, create_account, place_order):
    h = await auth_headers("alice@example.com")
    acct = (await create_account(h, starting_balance=Decimal("100000"))).json()
    aid = acct["id"]
    filled = (
        await place_order(h, aid, symbol="AAPL", side="BUY", order_type="MARKET", quantity="10")
    ).json()
    assert filled["status"] == "FILLED"

    r = await client.patch(
        f"/api/v1/orders/{filled['id']}", json={"quantity": "5"}, headers=h
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "not_modifiable"


async def test_amend_rolls_back_when_replacement_rejected(
    client, auth_headers, create_account, place_order
):
    h, aid, order = await _resting_limit(client, auth_headers, create_account, place_order)
    oid = order["id"]

    # Amend to a size the cash cannot cover -> replacement rejected; the original
    # must remain OPEN (the cancel rolled back with the transaction).
    r = await client.patch(
        f"/api/v1/orders/{oid}", json={"quantity": "10000000"}, headers=h
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "insufficient_buying_power"

    old = (await client.get(f"/api/v1/orders/{oid}", headers=h)).json()
    assert old["status"] == "OPEN"
    book = (await client.get(f"/api/v1/accounts/{aid}/orders?status=OPEN", headers=h)).json()
    assert [o["id"] for o in book] == [oid]


async def test_modify_requires_a_field(client, auth_headers, create_account, place_order):
    h, aid, order = await _resting_limit(client, auth_headers, create_account, place_order)
    r = await client.patch(f"/api/v1/orders/{order['id']}", json={}, headers=h)
    assert r.status_code == 422  # pydantic validation: nothing to change


async def test_bulk_cancel_cancels_all_and_is_idempotent(
    client, auth_headers, create_account, place_order
):
    h = await auth_headers("alice@example.com")
    acct = (await create_account(h, starting_balance=Decimal("100000"))).json()
    aid = acct["id"]
    ids = []
    for _ in range(3):
        r = await place_order(
            h, aid, symbol="AAPL", side="BUY", order_type="LIMIT", quantity="1", limit_price="1.00"
        )
        ids.append(r.json()["id"])

    r = await client.delete(f"/api/v1/accounts/{aid}/orders", headers=h)
    assert r.status_code == 200, r.text
    got = {o["id"] for o in r.json()}
    assert got == set(ids)
    assert all(o["status"] == "CANCELLED" for o in r.json())

    # Idempotent: nothing active remains.
    again = await client.delete(f"/api/v1/accounts/{aid}/orders", headers=h)
    assert again.status_code == 200
    assert again.json() == []


async def test_bulk_cancel_foreign_account_is_empty(
    client, auth_headers, create_account, place_order
):
    alice = await auth_headers("alice@example.com")
    acct = (await create_account(alice, starting_balance=Decimal("100000"))).json()
    await place_order(
        alice, acct["id"], symbol="AAPL", side="BUY", order_type="LIMIT", quantity="1", limit_price="1.00"
    )

    bob = await auth_headers("bob@example.com")
    r = await client.delete(f"/api/v1/accounts/{acct['id']}/orders", headers=bob)
    assert r.status_code == 200
    assert r.json() == []

    # Alice's order is untouched.
    book = (
        await client.get(f"/api/v1/accounts/{acct['id']}/orders?status=OPEN", headers=alice)
    ).json()
    assert len(book) == 1


async def test_replacement_key_binds_original_and_effective_terms(client, auth_headers, create_account, place_order):
    h = await auth_headers("alice@example.com")
    aid = (await create_account(h, starting_balance=Decimal("100000"))).json()["id"]

    async def submit(key, price):
        return await place_order(h, aid, order_type="LIMIT", quantity="10", limit_price=price, client_order_id=key)

    old = (await submit("old", "1")).json()
    other = (await submit("other", "2")).json()
    path = "/api/v1/orders/" + old["id"]
    book = f"/api/v1/accounts/{aid}/orders?status=OPEN"

    async def open_ids():
        return {o["id"] for o in (await client.get(book, headers=h)).json()}

    def conflict(response):
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "idempotency_conflict"

    # The other order even has the exact terms we want. Neither existing
    # submission identifies a replacement for this original.
    change = {"limit_price": "2", "client_order_id": "replacement"}
    for key in ("old", "other"):
        conflict(await client.patch(path, headers=h, json=dict(change, client_order_id=key)))
        assert await open_ids() == {old["id"], other["id"]}

    response = await client.patch(path, headers=h, json=change)
    assert response.status_code == 200
    result = response.json()
    assert result["replaces_order_id"] == old["id"] and result["status"] == "OPEN"
    assert result["id"] not in {old["id"], other["id"]}
    for retry in (change, dict(change, limit_price="2.00", quantity="10")):
        replay = await client.patch(path, headers=h, json=retry)
        assert replay.status_code == 200 and replay.json() == result
    readback = await client.get("/api/v1/orders/" + result["id"], headers=h)
    assert readback.json()["replaces_order_id"] == old["id"]
    for wrong in (dict(limit_price="3"), dict(quantity="11"), dict(stop_price="1")):
        conflict(await client.patch(path, headers=h, json=change | wrong))
    conflict(await client.patch("/api/v1/orders/" + other["id"], headers=h, json=change))
    conflict(await submit("replacement", "2"))
    conflict(await submit("other", "3"))
    assert await open_ids() == {result["id"], other["id"]}


async def test_filled_replacement_retry_returns_the_same_fills(client, auth_headers, create_account, place_order):
    h, aid, old = await _resting_limit(client, auth_headers, create_account, place_order, qty="1")
    path = "/api/v1/orders/" + old["id"]
    change = {"limit_price": "9999", "client_order_id": "now-marketable"}
    placed = await client.patch(path, headers=h, json=change)
    assert placed.status_code == 200 and placed.json()["status"] == "FILLED"
    assert placed.json()["fills"]
    replay = await client.patch(path, headers=h, json=change)
    assert replay.status_code == 200 and replay.json() == placed.json()
    history = (await client.get(f"/api/v1/accounts/{aid}/orders", headers=h)).json()
    assert {row["id"] for row in history} == {old["id"], placed.json()["id"]}


async def test_replayed_requests_have_no_second_notification_or_stop_evaluation(
    app, client, auth_headers, create_account, place_order, monkeypatch
):
    headers = await auth_headers("notifications@example.com")
    account = (await create_account(headers)).json()["id"]
    push, evaluate = AsyncMock(), AsyncMock()
    monkeypatch.setattr(app.state.realtime, "broadcast_to_user", push)
    monkeypatch.setattr(app.state.execution_service, "evaluate_open_stops", evaluate)
    request = dict(order_type="LIMIT", limit_price="1", client_order_id="first")
    first = await place_order(headers, account, **request)
    assert first.status_code == 202
    replay = await place_order(headers, account, **request)
    assert replay.status_code == 202 and replay.json()["id"] == first.json()["id"]
    assert push.await_count == evaluate.await_count == 1

    path = "/api/v1/orders/" + first.json()["id"]
    change = dict(limit_price="9999", client_order_id="amend")
    amended = await client.patch(path, headers=headers, json=change)
    assert amended.status_code == 200 and amended.json()["fills"]
    assert (await client.patch(path, headers=headers, json=change)).json() == amended.json()
    assert [c.args[1]["order"]["status"] for c in push.await_args_list] == ["OPEN", "CANCELLED", "FILLED"]
    assert evaluate.await_count == 1


async def test_caught_replacement_rejection_cannot_commit_the_cancel(
    app, client, auth_headers, create_account, place_order
):
    headers, account, old = await _resting_limit(client, auth_headers, create_account, place_order)
    async with app.state.db.session_factory() as db:
        owner = await db.get(Account, UUID(account), with_for_update=True)
        order = await db.get(Order, UUID(old["id"]))
        with pytest.raises(OrderRejected) as exc:
            await app.state.execution_service.replace_order(
                db, owner, order, quantity=Decimal("10000000"), client_order_id="refused"
            )
        assert exc.value.code == "insufficient_buying_power"
        await db.commit()
    result = await client.get(f"/api/v1/accounts/{account}/orders", headers=headers)
    assert [(o["id"], o["status"]) for o in result.json()] == [(old["id"], "OPEN")]


async def test_api_rejects_terms_that_cannot_round_trip_in_the_order_ledger(
    client, auth_headers, create_account, place_order
):
    headers, account, original = await _resting_limit(client, auth_headers, create_account, place_order)
    path = "/api/v1/orders/" + original["id"]
    key = "precise"
    for field in ("quantity", "limit_price", "stop_price"):
        response = await client.patch(path, headers=headers, json={field: "2.000000001", "client_order_id": key})
        assert response.status_code == 422
    proposed = await place_order(headers, account, order_type="LIMIT", limit_price="2.000000001", client_order_id=key)
    assert proposed.status_code == 422
    assert (await client.get(path, headers=headers)).json()["status"] == "OPEN"
    change = {"limit_price": "2.00000001", "client_order_id": key}
    accepted = await client.patch(path, headers=headers, json=change)
    assert accepted.status_code == 200 and Decimal(accepted.json()["limit_price"]) == Decimal("2.00000001")
    replay = await client.patch(path, headers=headers, json={**change, "limit_price": "2.000000010"})
    assert replay.json() == accepted.json()
