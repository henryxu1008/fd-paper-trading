"""Signed native formats intercepted in memory, plus isolated Postgres order lifecycle tests."""
import json
import time
from decimal import Decimal
from urllib.parse import parse_qs
from uuid import uuid4

import aiohttp
import pytest
from sqlalchemy import select

from fd_paper_trading.paper_exchange import access
from fd_paper_trading.paper_exchange.order_wire import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_control import VenueOrder
from fd_paper_trading.paper_exchange.venue_native import list_cid, stop_cid
from fd_paper_trading.paper_exchange.venue_native_wire import NativeReport
from test_exchange_order_center import read
from test_exchange_venue_accounts import configure, entry, event
from test_exchange_venue_client import ACCOUNT, CID, OKX, PERMS, SPOT as LIMIT, client, ok, wire
from test_exchange_venue_execution import SPOT, YES, account, armed, desk, page, post, rehearse, ticket
from test_paper_exchange import user, venue, wallet

FEATURES = ["take_profit", "stop_loss", "trigger", "oco", "amend_quantity", "amend_price"]
PAIR = dict(kind="oco", trigger="51000", stop_trigger="49000", stop_price="48950")
BID = dict(kind="oco", trigger="1950", stop_trigger="2050", stop_price="2051")
BN = "GET", "/sapi/v1/account/apiRestrictions"
OK = "GET", "/api/v5/account/config"


def ready(handlers, provider, write=True):
    if provider == "binance":
        handlers[BN] = dict(PERMS, enableSpotAndMarginTrading=write)
        handlers["GET", "/api/v3/exchangeInfo"]["symbols"][0].update(
            ocoAllowed=True, amendAllowed=True, orderTypes=["LIMIT", "TAKE_PROFIT_LIMIT", "STOP_LOSS_LIMIT"])
        handlers["GET", "/api/v3/ticker/price"] = dict(symbol="BTCUSDT", price="2000")
    else:
        handlers[OK] = ok(dict(OKX, perm="read_only,trade" if write else "read_only"))
        handlers["GET", "/api/v5/market/ticker"] = ok(dict(instId="BTC-USDT", last="2000"))


def form(request):
    return {k: v[0] for k, v in parse_qs(request.body.decode()).items()}


def binance_oco(at, group=900):
    tp = dict(symbol="BTCUSDT", side="BUY", orderId=18, clientOrderId=CID, status="NEW", executedQty="0",
              stopPrice="1950", price="1951", origQty="0.1", type="TAKE_PROFIT_LIMIT", timeInForce="GTC",
              orderListId=group, time=at * 1000)
    sl = dict(tp, type="STOP_LOSS_LIMIT", orderId=19, clientOrderId=stop_cid(CID), stopPrice="2050", price="2051")
    return dict(contingencyType="OCO", listClientOrderId=list_cid(CID), orderListId=group, symbol="BTCUSDT",
                orders=[dict(symbol="BTCUSDT", orderId=x["orderId"], clientOrderId=x["clientOrderId"]) for x in (sl, tp)],
                orderReports=[tp, sl])


def test_binance_list_identifier_does_not_relax_child_identifiers():
    from fd_paper_trading.paper_exchange.order_wire import ProtocolError
    from fd_paper_trading.paper_exchange.venue_native_wire import _list_ids

    pair = binance_oco(1, "0")
    assert _list_ids(pair, "BTCUSDT", CID) == ("0", "18", "19")
    for invalid in (-1, None, False, "00", "1.0", "1" * 33):
        with pytest.raises(ProtocolError, match="unconfirmed"):
            _list_ids(dict(pair, orderListId=invalid), "BTCUSDT", CID)
    pair["orders"][0]["orderId"] = 0
    with pytest.raises(ProtocolError, match="unconfirmed"):
        _list_ids(pair, "BTCUSDT", CID)


@pytest.mark.parametrize("group", [0, 900])
async def test_binance_oco_lookup_after_lost_ack_pins_list_and_both_legs(wire, group):
    calls, h = wire
    ready(h, "binance")
    now = int(time.time())
    pair = binance_oco(now, group)
    tp, sl = pair["orderReports"]
    h["POST", "/api/v3/orderList/oco"] = aiohttp.ServerDisconnectedError("test-secret")
    api = client()
    fields = dict(LIMIT, price="1951", native=BID)
    await api.identity(True)
    rules = await api.preflight(fields)
    assert rules["native"] == FEATURES[:-1]
    with pytest.raises(VenueError, match="unavailable"):
        await api.place(CID, fields)
    params = form(calls[-1])
    assert params == dict(symbol="BTCUSDT", quantity="0.1", side="BUY", newOrderRespType="RESULT",
                          listClientOrderId=list_cid(CID), aboveType="STOP_LOSS_LIMIT", aboveClientOrderId=stop_cid(CID),
                          abovePrice="2051", aboveStopPrice="2050", aboveTimeInForce="GTC",
                          belowType="TAKE_PROFIT_LIMIT", belowClientOrderId=CID, belowPrice="1951",
                          belowStopPrice="1950", belowTimeInForce="GTC")
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, fields)
    ready(h, "binance", False)
    h["GET", "/api/v3/orderList"] = pair
    h["GET", "/api/v3/order"] = lambda r: {"18": tp, "19": sl}[r.url.query["orderId"]]
    tp.update(status="PARTIALLY_FILLED", executedQty="0.03")
    sl.update(status="CANCELED", clientOrderId="replaced-on-cancel")
    await api.identity()
    recovered = await api.manage_native("fetch", CID, dict(fields, created_at=now))
    assert calls[-3].url.query["origClientOrderId"] == list_cid(CID)
    assert recovered == NativeReport((Snapshot("partial", "18", "0.03"), Snapshot("canceled", "19", "0")), str(group))
    await api.identity()
    assert await api.manage_native("fetch", CID, fields, group=group, oid="18", peer="19") == recovered
    assert sum(r.url.path == "/api/v3/orderList" for r in calls) == 1
    for bad in (dict(orderListId=999), dict(time=(now - 40) * 1000), dict(stopPrice="2160"),
                dict(status="PARTIALLY_FILLED", executedQty="0.01")):
        old = sl.copy()
        sl.update(bad)
        await api.identity()
        with pytest.raises(VenueError, match="unconfirmed"):
            await api.manage_native("fetch", CID, dict(fields, created_at=now))
        sl.update(old)
    ready(h, "binance")
    h["DELETE", "/api/v3/orderList"] = dict(orderListId=group, symbol="BTCUSDT")
    await api.identity(True)
    canceled = await api.manage_native("cancel", CID, fields, oid="18", group=recovered.group_id, peer="19")
    assert canceled.state == "cancel_pending" and calls[-1].url.query["orderListId"] == str(group)
    assert sum(r.method == "POST" for r in calls) == 1


@pytest.mark.parametrize(("native", "expected"), [
    (dict(kind="stop_loss", trigger="2020"), "STOP_LOSS_LIMIT"),
    (dict(kind="take_profit", trigger="1980"), "TAKE_PROFIT_LIMIT"),
    (dict(kind="trigger", direction="below", trigger="1980"), "TAKE_PROFIT_LIMIT"),
    (dict(kind="trigger", direction="above", trigger="2020"), "STOP_LOSS_LIMIT"),
])
async def test_native_single_stop_never_sent_as_a_plain_limit_and_stale_trigger_fails(wire, native, expected):
    calls, h = wire
    ready(h, "binance")
    fields = dict(LIMIT, native=native)
    api = client()
    await api.identity(True)
    await api.preflight(fields)
    h["POST", "/api/v3/order"] = dict(binance_oco(int(time.time()))["orderReports"][0], orderListId=-1,
                                      type=expected, stopPrice=native["trigger"], price="2000")
    reply = await api.place(CID, fields)
    assert reply.orders[0].venue_order_id == "18"
    assert form(calls[-1])["type"] == expected and form(calls[-1])["stopPrice"] == native["trigger"]
    await api.identity(True)
    h["GET", "/api/v3/ticker/price"]["price"] = native["trigger"]
    with pytest.raises(VenueError, match="invalid"):
        await api.preflight(fields)
    assert sum(r.method == "POST" for r in calls) == 1


@pytest.mark.parametrize(("kind", "terms"), [
    ("oco", dict(ordType="oco", tpTriggerPx="1950", tpOrdPx="1951", tpTriggerPxType="last",
                 slTriggerPx="2050", slOrdPx="2051", slTriggerPxType="last")),
    ("stop_loss", dict(ordType="conditional", slTriggerPx="2050", slOrdPx="2051", slTriggerPxType="last")),
    ("take_profit", dict(ordType="conditional", tpTriggerPx="1950", tpOrdPx="1951", tpTriggerPxType="last")),
    ("trigger", dict(ordType="trigger", triggerPx="1950", orderPx="1951", triggerPxType="last")),
])
async def test_okx_algo_cancel_race_follows_verified_child_and_rejects_splits(wire, kind, terms):
    calls, h = wire
    ready(h, "okx")
    api = client("okx")
    now = int(time.time())
    if kind == "oco":
        native = BID
    elif kind == "trigger":
        native = dict(kind=kind, trigger="1950", direction="below")
    else:
        native = dict(kind=kind, trigger="2050" if kind == "stop_loss" else "1950")
    fields = dict(LIMIT, price="2051" if kind == "stop_loss" else "1951", native=native)
    payload = dict(terms, tdMode="cash", algoClOrdId=CID, instId="BTC-USDT", sz="0.1", side="buy")
    h["POST", "/api/v5/trade/order-algo"] = ok(dict(algoClOrdId=CID, algoId="21", sCode="0"))
    await api.identity(True)
    assert (await api.preflight(fields))["native"] == FEATURES
    placed = await api.place(CID, fields)
    assert placed.group_id == "21" and not placed.orders
    assert json.loads(calls[-1].body.decode()) == payload
    h["POST", "/api/v5/trade/cancel-algos"] = ok(dict(algoId="21", sCode="0"))
    await api.identity(True)
    assert (await api.manage_native("cancel", CID, fields, group="21")).state == "cancel_pending"
    assert json.loads(calls[-1].body.decode()) == [dict(instId="BTC-USDT", algoId="21")]
    ready(h, "okx", False)
    algo = dict(payload, instType="SPOT", state="effective", algoId="21", actualSide="sl", ordIdList=["901"],
                cTime=str(now * 1000))
    if kind == "trigger":
        algo["ordPx"] = algo.pop("orderPx")
    h["GET", "/api/v5/trade/order-algo"] = ok(algo)
    child = dict(instId="BTC-USDT", instType="SPOT", ordType="limit", ordId="901", algoId="21",
                 tdMode="cash", side="buy", sz="0.1", px="2051" if kind == "oco" else fields["price"],
                 state="partially_filled", accFillSz="0.06")
    h["GET", "/api/v5/trade/order"] = ok(child)
    await api.identity()
    report = await api.manage_native("fetch", CID, dict(fields, created_at=now))
    assert calls[-2].url.query["algoClOrdId"] == CID
    assert calls[-1].url.query["ordId"] == "901"
    assert report.orders == (Snapshot("partial", "901", "0.06"),)
    assert report.member == ("stop_loss" if kind == "oco" else None)
    for update in (dict(ordIdList=["901", "902"]), dict(algoClOrdId="wrong"), dict(sz="0.11"),
                   dict(cTime=str((now - 31) * 1000)), dict(state="canceled")):
        h["GET", "/api/v5/trade/order-algo"] = ok(dict(algo, **update))
        await api.identity()
        with pytest.raises(VenueError, match="unconfirmed"):
            await api.manage_native("fetch", CID, dict(fields, created_at=now))
    ready(h, "okx")
    h["POST", "/api/v5/trade/cancel-order"] = ok(dict(ordId="901", sCode="0"))
    await api.identity(True)
    await api.manage_native("cancel", CID, fields, oid="901", group="21")
    assert json.loads(calls[-1].body.decode()) == dict(instId="BTC-USDT", ordId="901")


async def enable_native(v, configure, provider, *, limit="100", daily="150"):
    from fd_paper_trading.paper_exchange.connections import SandboxOrder

    configure(entry(v.uid, id="desk", venue=provider, max_order=limit, max_daily=daily, write_env="FD_FIXTURE_WRITER"))
    if provider == "binance":
        async with v.state.db.session_factory.begin() as db:
            db.add(SandboxOrder(user_id=v.uid, request_id=uuid4(), venue=provider, binding="fixture",
                                client_id=uuid4().hex, venue_order_id="1", symbol="BTCUSDT", side="BUY",
                                quantity="0.00004", price="50000", filled="0", status="canceled",
                                created_at=1, updated_at=1))
    else:
        await rehearse(v)
    spec = dict(SPOT, native=FEATURES if provider == "okx" else FEATURES[:-1])
    v.client_stub.read.return_value["instruments"] = [spec]
    v.client_stub.preflight.side_effect = lambda fields: spec
    await post(v, "sync")
    await post(v, "arm", YES)
    return spec


async def test_missing_capability_invalid_geometry_and_worst_leg_limit_cannot_send(armed):
    v = armed
    await post(v, "orders", ticket(side="SELL", price="50950", native=PAIR), 422)
    v.client_stub.preflight.assert_not_awaited()
    spec = dict(SPOT, native=FEATURES)
    v.client_stub.read.return_value["instruments"] = [spec]
    await post(v, "sync")
    for bad in (dict(stop_price="0"), dict(stop_trigger="50010"), dict(stop_price="49000.001"),
                dict(stop_price="50100"), dict(trigger="49000"), dict(stop_price="49000", kind="stop_loss")):
        await post(v, "orders", ticket(side="SELL", price="50950", native=PAIR | bad), 422)
    await post(v, "orders", ticket(side="SELL", price="50950", native=PAIR | {"stop_price": "47000"}), 409)
    bid = dict(kind="oco", trigger="49000", stop_trigger="51000", stop_price="51001")
    await post(v, "orders", ticket(price="49050", native=bid, quantity="0.002"), 409)
    v.client_stub.preflight.assert_not_awaited()
    # The remote preflight removed support between synchronization and submission.
    await post(v, "orders", ticket(side="SELL", price="50950", native=PAIR), 422)
    v.client_stub.place.assert_not_called()


async def test_binance_one_reservation_two_legs_and_monotonic_atomic_updates(account, configure):
    v = account
    await enable_native(v, configure, "binance", daily="100")
    body = ticket(side="SELL", price="50950", native=PAIR)
    first, second = Snapshot("open", "81", "0"), Snapshot("open", "82", "0")
    v.client_stub.place.return_value = NativeReport((first, second), "100")
    await post(v, "orders", body)
    await post(v, "orders", body)
    v.client_stub.place.assert_awaited_once()
    rows = {o["member"]: o for o in (await desk(v))["orders"]}
    tp, sl = rows["take_profit"], rows["stop_loss"]
    assert tp["peer"] == sl["request_id"] and sl["peer"] == body["request_id"]
    assert sl["price"] == "48950" and tp["group_id"] == sl["group_id"] == "100"
    assert sl["client_id"] == stop_cid(tp["client_id"])
    async with v.state.db.session_factory() as db:
        orders = list(await db.scalars(select(VenueOrder).where(VenueOrder.owner == v.uid)))
        assert sum(o.notional for o in orders) == Decimal("50.95")
    await post(v, "orders", ticket(), 409)
    await post(v, "orders", dict(body, native=PAIR | {"trigger": "51500"}), 409)
    path = "orders/" + sl["request_id"]
    api = v.client_stub.manage_native
    # No state from a mismatched pair may be applied, even when the first leg was valid.
    api.return_value = NativeReport((Snapshot("partial", "81", "0.0002"), Snapshot("canceled", "999", "0")), "100")
    await post(v, path + "/refresh", expected=409)
    assert all(o["status"] == "unknown" and o["filled"] == "0" for o in (await desk(v))["orders"])
    api.return_value = NativeReport((Snapshot("partial", "81", "0.0002"), Snapshot("canceled", "82", "0")), "100")
    await post(v, path + "/refresh")
    rows = {o["member"]: o for o in (await desk(v))["orders"]}
    assert rows["take_profit"]["status"] == "partial" and rows["stop_loss"]["status"] == "canceled"
    assert api.await_args.kwargs["peer"] == "82"
    api.return_value = NativeReport(group_id="100", state="cancel_pending")
    path = "orders/" + tp["request_id"]
    await post(v, path + "/cancel", YES, 422)  # cancel needs only password
    await post(v, path + "/cancel", dict(current_password=YES["current_password"]))
    assert api.await_args.args[0] == "cancel"
    api.return_value = NativeReport((Snapshot("filled", "81", "0.001"), Snapshot("canceled", "82", "0")), "100")
    await post(v, path + "/refresh")
    assert {o["status"] for o in (await desk(v))["orders"]} == {"filled", "canceled"}
    assert await wallet(v) == v.initial


async def test_okx_oco_lost_ack_then_trigger_during_cancel_and_exact_child_history(account, configure):
    v = account
    await enable_native(v, configure, "okx")
    body = ticket(side="SELL", price="50950", native=PAIR)
    path = "orders/" + body["request_id"]
    v.client_stub.place.side_effect = VenueError("unavailable")
    await post(v, "orders", body, 409)
    await post(v, "orders", body)
    await post(v, path + "/cancel", dict(current_password=YES["current_password"]), 409)
    api = v.client_stub.manage_native
    api.return_value = NativeReport(group_id="15", state="open")
    await post(v, path + "/refresh")
    row, = (await desk(v))["orders"]
    assert row["group_id"] == "15" and row["venue_order_id"] is None
    api.return_value = NativeReport(group_id="15", state="cancel_pending")
    await post(v, path + "/cancel", dict(current_password=YES["current_password"]))
    assert api.await_args.kwargs["oid"] is None
    api.return_value = NativeReport((Snapshot("partial", "72", "0.0005"),), "15", member="stop_loss")
    await post(v, path + "/refresh")
    row, = (await desk(v))["orders"]
    assert row["venue_order_id"] == "72" and row["price"] == "48950" and row["member"] == "stop_loss"
    assert "original" not in row and not (await desk(v))["writable"]
    await post(v, "orders", body)
    v.client_stub.place.assert_awaited_once()
    api.return_value = NativeReport((Snapshot("canceled", "72", "0.0005"),), "15", member="stop_loss")
    await post(v, path + "/refresh")
    assert api.await_args.kwargs["oid"] == "72"
    at = access.now()
    trade = event("fill", product="spot", side="SELL", quantity="0.0005", price="48950", fee="-0.001", at=at)
    v.client_stub.read.return_value.update(events=[trade | {"order_id": "72"}, trade | {"id": "74", "order_id": "15"}])
    await post(v, "sync")
    details = await read(v, "/live/" + body["request_id"])
    assert details["attributed"] == "0.0005" and details["fees"] == [dict(asset="USDT", amount="-0.001")]
    assert details["order"]["price"] == "48950"
    assert await wallet(v) == v.initial


@pytest.mark.parametrize("provider", ["binance", "okx"])
async def test_signed_native_amend_is_one_write_followed_by_exact_order_readback(wire, provider):
    from fd_paper_trading.paper_exchange.venue_native_wire import LimitReport

    calls, h = wire
    ready(h, provider)
    rid = uuid4().hex
    api = client(provider)
    if provider == "binance":
        fields = dict(LIMIT, quantity="0.07")
        h["PUT", "/api/v3/order/amend/keepPriority"] = dict(amendedOrder=dict(
            symbol="BTCUSDT", orderId=18, origClientOrderId=CID, clientOrderId=CID, qty="0.070"))
        h["GET", "/api/v3/order"] = dict(symbol="BTCUSDT", orderId=18, type="LIMIT", side="BUY", timeInForce="GTC",
                                           status="PARTIALLY_FILLED", executedQty="0.02", origQty="0.07", price="2000")
    else:
        fields = dict(LIMIT, quantity="0.07", price="1999")
        h["POST", "/api/v5/trade/amend-order"] = ok(dict(reqId=rid, ordId="18", sCode="0"))
        h["GET", "/api/v5/trade/order"] = ok(dict(instId="BTC-USDT", instType="SPOT", ordId="18", ordType="limit",
                                                  tdMode="cash", side="buy", state="partially_filled", accFillSz="0.02",
                                                  sz="0.07", px="1999"))
    await api.identity(True)
    await api.preflight(fields)
    result = await api.amend(CID, "18", rid, fields, LIMIT)
    assert result == LimitReport(Snapshot("partial", "18", "0.02"), fields["price"], "0.07")
    with pytest.raises(VenueError, match="permissions"):
        await api.amend(CID, "18", rid, fields, LIMIT)
    assert calls[-1].method == "GET" and len([r for r in calls if r.method != "GET"]) == 1
    if provider == "binance":
        assert calls[-2].method == "PUT" and calls[-2].url.query["signature"]
        query = calls[-2].url.query
        assert (query["orderId"], query["newClientOrderId"], query["newQty"]) == ("18", CID, "0.07")
        assert "price" not in query
    else:
        assert json.loads(calls[-2].body.decode()) == dict(instId="BTC-USDT", ordId="18", reqId=rid,
                                                         cxlOnFail=False, newSz="0.07", newPx="1999")


def change_order(order, **terms):
    return dict(YES, revision=order["revision"], quantity=order["quantity"], price=order["price"],
                request_id=str(uuid4())) | terms


async def test_amend_replay_is_idempotent_and_stale_revision_cannot_change_user_intent(account, configure):
    from fd_paper_trading.paper_exchange.venue_native_wire import LimitReport

    v = account
    await enable_native(v, configure, "okx")
    original = ticket(quantity="0.002")
    path = "orders/" + original["request_id"]
    await post(v, "orders", original)
    first, = (await desk(v))["orders"]
    update = change_order(first, price="50100", quantity="0.001")
    # Background polls need fresh worker leases, but they must not
    # invalidate unchanged terms as the user reviews this amendment.
    v.client_stub.fetch.return_value = Snapshot("open", "42", "0")
    for _ in range(2):
        await post(v, path + "/refresh")
        assert (await desk(v))["orders"][0]["revision"] == first["revision"]
    for body, code in [(dict(update, confirmation="LIVE other"), 403), (dict(update, revision=9), 409),
                       (dict(update, quantity="0.003"), 409), (dict(update, quantity="0.002"), 409),
                       (dict(update, price="50100.011"), 422), (dict(update, quantity="0.0015"), 422),
                       (dict(update, price="54000"), 409), (dict(update, request_id=original["request_id"]), 409)]:
        await post(v, path + "/amend", body, code)
    v.client_stub.amend.assert_not_called()
    v.client_stub.amend.return_value = LimitReport(Snapshot("open", "42", "0"), "50100.00", "0.001")
    await post(v, path + "/amend", update)
    await post(v, path + "/amend", update)
    await post(v, "orders", original)
    await post(v, path + "/amend", dict(update, price="50101"), 409)
    await post(v, path + "/amend", dict(update, request_id=str(uuid4())), 409)
    v.client_stub.place.assert_awaited_once()
    v.client_stub.amend.assert_awaited_once()
    current, = (await desk(v))["orders"]
    assert current["price"] == "50100" and current["quantity"] == "0.001" and current["amended"]
    assert current["reserved_notional"] == first["reserved_notional"] == "100.00000000"
    assert current["client_id"] == first["client_id"] and current["venue_order_id"] == first["venue_order_id"]
    assert "pending" not in current
    detail = await read(v, "/live/" + original["request_id"])
    action, = detail["amendments"]
    assert action["previous"] == {"price": "50000", "quantity": "0.002"}
    assert action["status"] == "confirmed" and action["proposed"]["price"] == "50100"
    await post(v, "orders", ticket(request_id=update["request_id"]), 409)
    await post(v, path + "/amend", update, 404, auth=await user(v.client))


async def test_ambiguous_amend_survives_old_open_and_cancellation_race_without_retry(account, configure):
    from fd_paper_trading.paper_exchange.venue_native_wire import LimitReport

    v = account
    await enable_native(v, configure, "binance")
    original = ticket(quantity="0.002")
    path = "orders/" + original["request_id"]
    await post(v, "orders", original)
    first, = (await desk(v))["orders"]
    await post(v, path + "/amend", change_order(first, price="49900"), 422)
    change = change_order(first, quantity="0.001")
    v.client_stub.amend.side_effect = VenueError("unavailable")
    await post(v, path + "/amend", change, 409)
    await post(v, path + "/amend", change, 409)
    await post(v, "orders", ticket(), 409)
    v.client_stub.amendment_status.return_value = LimitReport(Snapshot("partial", "42", "0.0005"), "50000", "0.002")
    await post(v, path + "/refresh", expected=409)
    current, = (await desk(v))["orders"]
    assert current["quantity"] == "0.002" and current["pending"]["quantity"] == "0.001"
    assert current["filled"] == "0.0005" and current["status"] == "unknown"
    await post(v, path + "/cancel", dict(current_password=YES["current_password"]))
    assert (await desk(v))["orders"][0]["status"] == "cancel_pending"
    # A late fill of the old order is terminal, even after the cancel acknowledgement.
    v.client_stub.amendment_status.return_value = LimitReport(Snapshot("filled", "42", "0.002"), "50000", "0.002")
    await post(v, path + "/refresh")
    detail = await read(v, "/live/" + original["request_id"])
    assert detail["amendments"][0]["status"] == "superseded"
    assert detail["order"]["status"] == "filled" and "pending" not in detail["order"]
    v.client_stub.amend.assert_awaited_once()
    v.client_stub.cancel.assert_awaited_once()
    v.client_stub.place.assert_awaited_once()


async def test_request_accepted_but_old_terms_remain_pending_until_confirmed_after_disconnect(account, configure):
    from fd_paper_trading.paper_exchange.venue_native_wire import LimitReport

    v = account
    await enable_native(v, configure, "okx")
    original = ticket(quantity="0.002")
    path = "orders/" + original["request_id"]
    await post(v, "orders", original)
    order, = (await desk(v))["orders"]
    change = change_order(order, quantity="0.001")
    v.client_stub.amend.return_value = LimitReport(Snapshot("open", "42", "0"), "50000", "0.002")
    await post(v, path + "/amend", change, 409)
    v.client_stub.amendment_status.return_value = LimitReport(Snapshot("open", "99", "0"), "50000", "0.001")
    await post(v, path + "/refresh", expected=409)
    assert (await desk(v))["orders"][0]["status"] == "unknown"
    v.client_stub.amendment_status.return_value = LimitReport(Snapshot("partial", "42", "0.0008"), "50000", "0.001")
    await post(v, path + "/refresh")
    await post(v, path + "/amend", change)
    after, = (await desk(v))["orders"]
    assert "pending" not in after and after["quantity"] == "0.001" and after["status"] == "partial"
    v.client_stub.amend.assert_awaited_once()


async def test_cancel_and_second_amend_cannot_race_a_reserved_native_change(account, configure):
    import asyncio

    from fd_paper_trading.paper_exchange.venue_native_wire import LimitReport

    v = account
    await enable_native(v, configure, "okx")
    body = ticket(quantity="0.002")
    await post(v, "orders", body)
    original, = (await desk(v))["orders"]
    path = "orders/" + original["request_id"]
    intent = change_order(original, quantity="0.001")
    started, release = asyncio.Event(), asyncio.Event()

    async def paused(*args):
        started.set()
        await release.wait()
        return LimitReport(Snapshot("partial", "42", "0.0005"), "50000", "0.001")

    v.client_stub.amend.side_effect = paused
    first = asyncio.create_task(post(v, path + "/amend", intent))
    try:
        await asyncio.wait_for(started.wait(), 20)
        await post(v, path + "/cancel", dict(current_password=YES["current_password"]), 409)
        await post(v, path + "/amend", intent, 409)
        await post(v, path + "/amend", dict(intent, request_id=str(uuid4())), 409)
        await post(v, path + "/refresh", expected=409)
        assert not (await desk(v))["writable"]
        v.client_stub.cancel.assert_not_awaited()
    finally:
        release.set()
        await first
    row, = (await desk(v))["orders"]
    assert row["revision"] == 2 and row["status"] == "partial" and row["quantity"] == "0.001"
    assert "pending" not in row and row["filled"] == "0.0005"
    v.client_stub.amend.assert_awaited_once()


@pytest.mark.parametrize("group", [0, 900])
async def test_binance_native_pair_across_full_signed_api_and_replay(account, configure, wire, monkeypatch, group):
    from fd_paper_trading.paper_exchange.venue_client_read import _event
    from fd_paper_trading.paper_exchange.venue_config import Account

    calls, h = wire
    v = account
    spec = await enable_native(v, configure, "binance")
    spec["min_notional"] = "5"
    await post(v, "sync")
    ready(h, "binance")
    h["GET", "/api/v3/account"] = dict(ACCOUNT, uid=123456789)
    h["GET", "/api/v3/ticker/price"]["price"] = "50000"
    monkeypatch.setattr(Account, "client", lambda self, write=False: client("binance"))
    body = ticket(side="SELL", price="50950", native=PAIR)

    events = []

    def accept(req):
        params = form(req)
        cid = params["aboveClientOrderId"]
        assert params["belowClientOrderId"] == stop_cid(cid)
        assert params["abovePrice"] == "50950" and params["belowPrice"] == "48950"
        pair = binance_oco(access.now(), group)
        pair["listClientOrderId"] = list_cid(cid)
        tp, sl = pair["orderReports"]
        tp.update(clientOrderId=cid, price="50950", stopPrice="51000", side="SELL", origQty="0.001")
        sl.update(clientOrderId=stop_cid(cid), price="48950", stopPrice="49000", side="SELL", origQty="0.001")
        pair["orders"] = [dict(symbol=x["symbol"], orderId=x["orderId"], clientOrderId=x["clientOrderId"]) for x in (sl, tp)]
        events.extend(_event(dict(x, updateTime=x["time"]), "BTCUSDT", "spot", "order", True) for x in (tp, sl))
        return pair

    h["POST", "/api/v3/orderList/oco"] = accept
    await post(v, "orders", body)
    await post(v, "orders", body)
    assert len(events) == 2 and all(e["list_id"] == str(group) for e in events)
    monkeypatch.setattr(Account, "client", lambda self, write=False: v.client_stub)
    v.client_stub.read.return_value["events"] = events
    await post(v, "sync")
    assert (await desk(v))["matched"]
    rows = (await read(v, environment="live", q=str(group)))["items"]
    assert len(rows) == 2 and all(r["group_id"] == str(group) and not r["attention"] for r in rows)
    assert {r["member"] for r in rows} == {"take_profit", "stop_loss"}
    assert {r["reference"] for r in rows} == {r["peer"] for r in rows}
    assert {r["venue_order_id"] for r in rows} == {"18", "19"}
    assert len([r for r in calls if r.method != "GET"]) == 1


@pytest.mark.parametrize("reason", ["kill", "disarm", "expired", "read_denied"])
async def test_revocation_between_intent_and_write_does_not_leave_an_unsent_amendment_pending(
    account, configure, monkeypatch, reason,
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from fd_paper_trading.paper_exchange import venue_control
    from fd_paper_trading.paper_exchange.venue_amend import Amendment
    from fd_paper_trading.paper_exchange.venue_client_transport import GrantExpired

    v = account
    await enable_native(v, configure, "okx")
    body = ticket(quantity="0.002")
    await post(v, "orders", body)
    original, = (await desk(v))["orders"]
    path = "orders/" + original["request_id"] + "/amend"
    intent = change_order(original, quantity="0.001")
    commit = AsyncSession.commit

    async def after_intent(db):
        releasing = any(isinstance(item, Amendment) for item in db.new)
        await commit(db)
        if releasing and reason == "disarm":
            async with v.state.db.session_factory() as other:
                await venue_control.disarm(other, venue_control.target(v.uid, "desk"))
        if releasing and reason == "kill":
            monkeypatch.setattr(v.state.settings, "live_kill_switch", True)

    monkeypatch.setattr(AsyncSession, "commit", after_intent)
    if reason == "expired":
        v.client_stub.amend.side_effect = GrantExpired("permissions")
    elif reason == "read_denied":
        # Permission failure can also occur on the readback after a write.
        v.client_stub.amend.side_effect = VenueError("auth")
    await post(v, path, intent, 409 if reason == "read_denied" else 403)
    detail = await read(v, "/live/" + original["request_id"])
    current, attempt = detail["order"], detail["amendments"][0]
    assert current["quantity"] == "0.002"
    if reason == "read_denied":
        assert current["status"] == "unknown" and current["pending"]["quantity"] == "0.001"
        assert attempt["status"] == "pending" and attempt["resolved_at"] is None
    else:
        assert current["status"] == "open" and "pending" not in current
        assert attempt["status"] == "not_sent" and attempt["resolved_at"] is not None
    assert v.client_stub.amend.await_count == int(reason in ("expired", "read_denied"))
    v.client_stub.cancel.assert_not_called()


async def test_sweeper_checks_once_per_group_and_keeps_tracking_a_surviving_stop(account, configure):
    from fd_paper_trading.paper_exchange import venue_plans

    v = account
    await enable_native(v, configure, "binance")
    order = ticket(side="SELL", price="50950", native=PAIR)
    first, second = Snapshot("open", "81", "0"), Snapshot("open", "82", "0")
    v.client_stub.place.return_value = NativeReport((first, second), "100")
    await post(v, "orders", order)
    api = v.client_stub.manage_native
    api.return_value = NativeReport((first, second), "100")
    initial = {o["request_id"]: o["revision"] for o in (await desk(v))["orders"]}
    assert await venue_plans.sweep(v.state) == (1, 0)
    api.assert_awaited_once()
    assert {o["request_id"]: o["revision"] for o in (await desk(v))["orders"]} == initial
    risk = (await page(v))["risk"]
    assert risk["orders"] == 1 and Decimal(risk["pending"]) == Decimal(risk["daily"]) == Decimal("50.95")
    canceled = Snapshot("canceled", "81", "0")
    api.return_value = NativeReport((canceled, Snapshot("partial", "82", "0.0005")), "100")
    assert await venue_plans.sweep(v.state) == (1, 0)
    partial = {o["member"]: o for o in (await desk(v))["orders"]}
    assert partial["stop_loss"]["revision"] > initial[partial["stop_loss"]["request_id"]]
    assert partial["take_profit"]["status"] == "canceled"
    assert partial["stop_loss"]["filled"] == "0.0005"
    # The original sibling holds the reservation, even after cancellation.
    risk = (await page(v))["risk"]
    assert risk["orders"] == 1 and Decimal(risk["pending"]) == Decimal("50.95")
    api.return_value = NativeReport((canceled, Snapshot("filled", "82", "0.001")), "100")
    assert await venue_plans.sweep(v.state) == (1, 0)
    assert await venue_plans.sweep(v.state) == (1, 0)
    assert api.await_count == 3
    assert {o["status"] for o in (await desk(v))["orders"]} == {"filled", "canceled"}
    risk = (await page(v))["risk"]
    assert risk["orders"] == 0 and Decimal(risk["pending"]) == 0
    assert Decimal(risk["daily"]) == Decimal("50.95")
