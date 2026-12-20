"""Offline production-format requests. Intercept signed traffic before any connection."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs

import aiohttp
import pytest

from fd_paper_trading.paper_exchange.venue_client import Snapshot, VenueClient, VenueError

CID = "abcd0123" * 4
SPOT = dict(product="spot", symbol="BTCUSDT", quantity="0.1", price="2000", leverage="1",
            margin_mode="cash", position_mode="net", reduce_only=False, side="BUY")
SWAP = {**SPOT, "product": "swap", "quantity": "2", "leverage": "2", "margin_mode": "isolated"}
PERMS = dict(enableReading=True, enableSpotAndMarginTrading=False, enableWithdrawals=False,
             enableInternalTransfer=False, enableFutures=False, enableVanillaOptions=False,
             enableMargin=False, enableFixApiTrade=False, enablePortfolioMarginTrading=False, permitsUniversalTransfer=False)
ACCOUNT = dict(accountType="SPOT", canTrade=True, canWithdraw=True, uid=4242,
               balances=[dict(asset="BTC", free="0.1", locked="0.2"), dict(asset="USDT", free="10", locked="2")])
OKX = dict(uid="4242", perm="read_only", acctLv="2", posMode="net_mode", enableSpotBorrow=False)
ORDER = dict(symbol="BTCUSDT", clientOrderId=CID, type="LIMIT", timeInForce="GTC",
             status="NEW", orderId=18, executedQty="0")
ACK = dict(clOrdId=CID, ordId="18", sCode="0")


def client(venue="binance"):
    return VenueClient(venue, "test-key", "test-secret", "test-passphrase")


def ok(*rows):
    return {"code": "0", "data": list(rows)}


@pytest.fixture
def wire(monkeypatch):
    calls, handlers = [], {}
    init = aiohttp.ClientSession.__init__

    async def intercept(request, _send):
        calls.append(request)
        route = (request.method, request.url.path)
        if route not in handlers:
            pytest.fail(f"Unexpected {route}")
        result = handlers[route]
        if callable(result):
            result = result(request)
        if isinstance(result, Exception):
            raise result
        status, payload = result if isinstance(result, tuple) else (200, result)
        response = MagicMock(status=status, connection=None, _raw_cookie_headers=None)
        response.__aenter__.return_value = response
        response.headers = {"Location": "https://other.invalid/"}

        async def blocks(size):
            yield json.dumps(payload).encode()

        response.content.iter_chunked = blocks
        return response

    def setup(self, **kwargs):
        kwargs["middlewares"] = (*kwargs.get("middlewares", ()), intercept)
        init(self, **kwargs)

    monkeypatch.setattr(aiohttp.ClientSession, "__init__", setup)
    handlers["GET", "/sapi/v1/account/apiRestrictions"] = PERMS
    handlers["GET", "/api/v3/account"] = ACCOUNT
    handlers["GET", "/api/v5/account/config"] = ok(OKX)
    handlers["GET", "/api/v5/public/instruments"] = lambda req: ok(dict(
        instId=req.url.query["instId"], instType=req.url.query["instType"], state="live",
        baseCcy=req.url.query["instId"].split("-")[0], quoteCcy="USDT", tickSz="0.01", minSz="0.001",
        lotSz="0.001", ctType="linear", settleCcy="USDT", ctValCcy="BTC", ctVal="0.001"))
    handlers["GET", "/api/v3/exchangeInfo"] = {"symbols": [dict(
        symbol="BTCUSDT", baseAsset="BTC", quoteAsset="USDT", status="TRADING", orderTypes=["LIMIT"],
        isSpotTradingAllowed=True, filters=[dict(filterType="PRICE_FILTER", tickSize="0.01"),
        dict(filterType="LOT_SIZE", stepSize="0.001", minQty="0.001"), dict(filterType="NOTIONAL", minNotional="5")])]}
    return calls, handlers


@pytest.mark.parametrize("venue,write,permissions", [
    ("binance", False, {**PERMS, "enableSpotAndMarginTrading": True}),
    ("binance", False, {**PERMS, "enableFutures": True}),
    ("binance", False, {**PERMS, "enableWithdrawals": True}),
    ("binance", False, {**PERMS, "enableFuturePrivilege": True}),
    ("binance", False, {"enableReading": True}),
    ("binance", True, PERMS),
    ("binance", True, {**PERMS, "enableSpotAndMarginTrading": True, "permitsUniversalTransfer": True}),
    ("okx", False, ok({**OKX, "perm": "read_only,trade"})),
    ("okx", False, ok({**OKX, "perm": ""})),
    ("okx", True, ok({**OKX, "perm": "read_only,trade,withdraw"})),
    ("okx", True, ok(OKX)),
])
async def test_access_denied_without_complete_exact_key_permissions(wire, venue, write, permissions):
    calls, handlers = wire
    handlers["GET", "/api/v5/account/config" if venue == "okx" else "/sapi/v1/account/apiRestrictions"] = permissions
    api = client(venue)
    with pytest.raises(VenueError, match="permissions"):
        await api.identity(write=write)
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, SPOT)
    assert len(calls) == 1


async def test_read_only_identity_never_grants_order_or_cancel(wire):
    calls, _ = wire
    api = client()
    assert await api.identity() == "4242"
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, SPOT)
    assert await api.identity() == "4242"
    with pytest.raises(VenueError, match="permissions"):
        await api.cancel(CID, "spot", "BTCUSDT")
    assert [c.method for c in calls] == ["GET"] * 4


async def test_binance_signed_spot_and_recovery_after_cancel_was_not_acknowledged(wire):
    calls, handlers = wire
    handlers["GET", "/sapi/v1/account/apiRestrictions"] = {**PERMS, "enableSpotAndMarginTrading": True}
    handlers["POST", "/api/v3/order"] = ORDER
    handlers["DELETE", "/api/v3/order"] = aiohttp.ServerDisconnectedError("test-secret")
    handlers["GET", "/api/v3/order"] = {**ORDER, "clientOrderId": "replacement", "status": "CANCELED"}
    api = client()
    assert await api.identity(True) == "4242"
    await api.preflight(SPOT)
    assert await api.place(CID, SPOT) == Snapshot("open", "18", "0")
    assert parse_qs(calls[-1].body.decode()) == dict(
        symbol=["BTCUSDT"], price=["2000"], quantity=["0.1"], timeInForce=["GTC"], type=["LIMIT"],
        side=["BUY"], newOrderRespType=["RESULT"], newClientOrderId=[CID],
    )
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, SPOT)
    await api.identity(True)
    with pytest.raises(VenueError, match="unavailable"):
        await api.cancel(CID, "spot", "BTCUSDT", "18")
    await api.identity(True)
    assert await api.fetch(CID, "spot", "BTCUSDT", "18") == Snapshot("canceled", "18", "0")
    lookups = [c for c in calls if c.url.path == "/api/v3/order" and c.method != "POST"]
    assert [c.method for c in lookups] == ["DELETE", "GET"]
    for call in lookups:
        assert call.url.query["orderId"] == "18" and call.url.query["symbol"] == "BTCUSDT"
        assert not {"origClientOrderId", "newClientOrderId"} & call.url.query.keys()
    assert [c.method for c in calls if c.method != "GET"] == ["POST", "DELETE"]
    for call in calls:
        assert call.url.host == "api.binance.com" and call.url.scheme == "https"
        if call.url.path == "/api/v3/exchangeInfo":
            assert "X-MBX-APIKEY" not in call.headers and "signature" not in call.url.query
        else:
            assert call.headers["X-MBX-APIKEY"] == "test-key" and call.url.query["signature"]


@pytest.mark.parametrize("reply,reason", [
    ((451, {}), "restricted"), ((307, ORDER), "unavailable"), ((401, {}), "auth"),
    ((400, {"code": -1013, "msg": "test-secret"}), "rejected"), (TimeoutError("test-secret"), "unavailable"),
    ({**ORDER, "symbol": "ETHUSDT"}, "unavailable"), ({**ORDER, "clientOrderId": "other"}, "unavailable"),
])
async def test_ambiguous_submissions_and_failures_are_scrubbed_and_never_retried(wire, reply, reason, caplog):
    calls, handlers = wire
    handlers["GET", "/sapi/v1/account/apiRestrictions"] = {**PERMS, "enableSpotAndMarginTrading": True}
    handlers["POST", "/api/v3/order"] = reply
    api = client()
    await api.identity(True)
    await api.preflight(SPOT)
    with pytest.raises(VenueError) as exc:
        await api.place(CID, SPOT)
    assert str(exc.value) == exc.value.code == reason
    assert "test-secret" not in caplog.text + repr(exc.value)
    assert sum(c.method == "POST" for c in calls) == 1


@pytest.mark.parametrize("order", [SPOT, SWAP, {**SWAP, "reduce_only": True, "side": "SELL", "margin_mode": "cross"}])
async def test_okx_signed_cash_and_swap_never_adjust_account_configuration(wire, order):
    calls, handlers = wire
    handlers["GET", "/api/v5/account/config"] = ok({**OKX, "perm": "read_only,trade"})
    handlers["GET", "/api/v5/account/leverage-info"] = ok(
        dict(instId="BTC-USDT-SWAP", lever="2", posSide="net", mgnMode="isolated"))
    handlers["POST", "/api/v5/trade/order"] = ok(ACK)
    handlers["POST", "/api/v5/trade/cancel-order"] = ok(ACK)
    swap = order["product"] == "swap"
    inst = "BTC-USDT-SWAP" if swap else "BTC-USDT"
    handlers["GET", "/api/v5/trade/order"] = ok({
        **ACK, "instId": inst, "instType": order["product"].upper(), "ordType": "limit", "posSide": "net",
        "tdMode": order["margin_mode"], "state": "canceled", "accFillSz": "0",
    })
    api = client("okx")
    assert await api.identity(True) == "4242"
    await api.preflight(order)
    assert await api.place(CID, order) == Snapshot("open", "18")
    fields = dict(instId=inst, clOrdId=CID, tdMode=order["margin_mode"], ordType="limit",
                  side=order["side"].lower(), px=order["price"], sz=order["quantity"])
    if swap:
        fields.update(reduceOnly=order["reduce_only"], posSide="net")
    assert json.loads(calls[-1].body.decode()) == fields
    await api.identity(True)
    assert await api.cancel(CID, order["product"], "BTCUSDT", "18") == Snapshot("cancel_pending", "18")
    assert json.loads(calls[-1].body.decode()) == {"instId": inst, "ordId": "18"}
    await api.identity(True)
    assert await api.fetch(CID, order["product"], "BTCUSDT", "18") == Snapshot("canceled", "18", "0")
    assert dict(calls[-1].url.query) == {"instId": inst, "ordId": "18"}
    for call in calls:
        assert call.url.host == "openapi.okx.com" and call.url.scheme == "https"
        assert "x-simulated-trading" not in call.headers
        if call.url.path == "/api/v5/public/instruments":
            assert not any(k.startswith("OK-ACCESS-") for k in call.headers)
            continue
        assert call.headers["OK-ACCESS-KEY"] == "test-key"
        assert call.headers["OK-ACCESS-PASSPHRASE"] == "test-passphrase"
        assert call.headers["OK-ACCESS-SIGN"]


@pytest.mark.parametrize("venue", ["binance", "okx"])
@pytest.mark.parametrize("order_id", [None, "0", "01", "untrusted", "2" * 33])
async def test_cancel_never_uses_a_reusable_client_id(wire, venue, order_id):
    calls, handlers = wire
    handlers["GET", "/sapi/v1/account/apiRestrictions"] = {**PERMS, "enableSpotAndMarginTrading": True}
    handlers["GET", "/api/v5/account/config"] = ok({**OKX, "perm": "read_only,trade"})
    api = client(venue)
    await api.identity(True)
    with pytest.raises(VenueError, match="unconfirmed"):
        await api.cancel(CID, "spot", "BTCUSDT", order_id)
    assert all(c.method == "GET" for c in calls)


@pytest.mark.parametrize("venue", ["binance", "okx"])
@pytest.mark.parametrize("action", ["fetch", "cancel"])
async def test_wrong_remote_id_never_falls_back_to_client_id(wire, venue, action):
    calls, handlers = wire
    handlers["GET", "/sapi/v1/account/apiRestrictions"] = {**PERMS, "enableSpotAndMarginTrading": True}
    handlers["GET", "/api/v5/account/config"] = ok({**OKX, "perm": "read_only,trade"})
    handlers["GET", "/api/v3/order"] = ORDER
    handlers["DELETE", "/api/v3/order"] = {**ORDER, "status": "CANCELED"}
    handlers["GET", "/api/v5/trade/order"] = ok({
        **ACK, "instId": "BTC-USDT", "instType": "SPOT", "ordType": "limit",
        "tdMode": "cash", "state": "canceled", "accFillSz": "0",
    })
    handlers["POST", "/api/v5/trade/cancel-order"] = ok(ACK)
    api = client(venue)
    await api.identity(True)
    before = len(calls)
    with pytest.raises(VenueError, match="unavailable"):
        await getattr(api, action)(CID, "spot", "BTCUSDT", "19")
    assert len(calls) == before + 1


@pytest.mark.parametrize("venue,change", [
    ("binance", {}), ("binance", {"time": 1699999969000}), ("binance", {"origQty": "0.2"}),
    ("binance", {"side": "SELL"}), ("binance", {"price": "NaN"}), ("binance", {"time": None}),
    ("okx", {}), ("okx", {"cTime": "1700000200000"}), ("okx", {"tdMode": "cross"}),
    ("okx", {"reduceOnly": "true"}), ("okx", {"sz": "1"}), ("okx", {"px": "1900"}),
])
async def test_unacknowledged_placement_requires_matching_terms_and_creation_time(wire, venue, change):
    calls, handlers = wire
    handlers["GET", "/api/v3/order"] = {
        **ORDER, "time": 1700000000100, "price": "2000.00000000", "origQty": "0.1000", "side": "BUY", **change,
    }
    handlers["GET", "/api/v5/trade/order"] = ok({
        **ACK, "instId": "BTC-USDT-SWAP", "instType": "SWAP", "ordType": "limit", "posSide": "net",
        "tdMode": "isolated", "reduceOnly": "false", "state": "live", "accFillSz": "0", "sz": "2",
        "px": "2000.0", "side": "buy", "cTime": "1700000000200", **change,
    })
    expected = {**(SPOT if venue == "binance" else SWAP), "created_at": 1700000000}
    api = client(venue)
    await api.identity()
    result = api.fetch(CID, expected["product"], "BTCUSDT", expected=expected)
    if change:
        with pytest.raises(VenueError, match="unconfirmed"):
            await result
    else:
        assert await result == Snapshot("open", "18", "0")
    query = calls[-1].url.query
    assert query["origClientOrderId" if venue == "binance" else "clOrdId"] == CID
    assert all(c.method == "GET" for c in calls)


@pytest.mark.parametrize("config,order", [
    ({"posMode": "long_short_mode"}, SWAP), ({"acctLv": "4"}, SWAP), ({"enableSpotBorrow": True}, SPOT),
    ({}, {**SPOT, "quantity": "0"}), ({}, {**SPOT, "symbol": "ANYUSDT"}), ({}, {**SPOT, "reduce_only": True}),
    ({}, {**SWAP, "leverage": "10"}),
])
async def test_okx_unknown_modes_and_mismatched_leverage_are_refused(wire, config, order):
    calls, handlers = wire
    handlers["GET", "/api/v5/account/config"] = ok({**OKX, "perm": "read_only,trade", **config})
    handlers["GET", "/api/v5/account/leverage-info"] = ok(
        dict(instId="BTC-USDT-SWAP", lever="2", posSide="net", mgnMode="isolated"))
    api = client("okx")
    await api.identity(True)
    with pytest.raises(VenueError, match="unsupported|conflict"):
        await api.preflight(order)
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, order)
    assert all(c.method == "GET" for c in calls)


async def test_preflight_cannot_authorize_changed_terms_or_another_key(wire):
    calls, handlers = wire
    handlers["GET", "/sapi/v1/account/apiRestrictions"] = {**PERMS, "enableSpotAndMarginTrading": True}
    api = client()
    await api.identity(True)
    order = dict(SPOT)
    await api.preflight(order)
    order["price"] = "1"
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, order)
    await api.identity(True)
    await api.preflight(SPOT)
    await api.identity(True)
    with pytest.raises(VenueError, match="permissions"):
        await api.place(CID, SPOT)
    assert all(c.method == "GET" for c in calls)


def binance_read(handlers):
    handlers["GET", "/sapi/v1/capital/deposit/hisrec"] = []
    handlers["GET", "/sapi/v1/capital/withdraw/history"] = []
    handlers["GET", "/sapi/v1/asset/transfer"] = dict(total=0, rows=[])
    now = (int(time.time()) - 10) * 1000
    handlers["GET", "/api/v3/exchangeInfo"] = {"symbols": [
        dict(symbol=s, baseAsset=s[:-4], quoteAsset="USDT", status="TRADING", orderTypes=["LIMIT"],
             isSpotTradingAllowed=True, filters=[
                 dict(filterType="PRICE_FILTER", tickSize="0.01"),
                 dict(filterType="LOT_SIZE", stepSize="0.001", minQty="0.001"),
                 dict(filterType="NOTIONAL", minNotional="5"),
             ]) for s in ("BTCUSDT", "ETHUSDT")
    ]}
    handlers["GET", "/api/v3/ticker/price"] = [
        dict(symbol="BTCUSDT", price="60000"), dict(symbol="ETHUSDT", price="2500"),
    ]
    handlers["GET", "/api/v3/openOrders"] = lambda r: [
        dict(orderId=42, symbol=r.url.query["symbol"], status="NEW", price="1000", side="SELL",
             updateTime=now - 3 * 86400000, origQty="1")
    ]
    handlers["GET", "/api/v3/allOrders"] = lambda r: [
        dict(orderId=43, symbol=r.url.query["symbol"], status="FILLED", price="2000", side="BUY",
             updateTime=now, origQty="2")
    ]
    handlers["GET", "/api/v3/myTrades"] = lambda r: [
        dict(id=32, orderId=43, symbol=r.url.query["symbol"], isBuyer=True, price="2000", commission="0.003",
             commissionAsset="BTC", qty="2", time=now)
    ]


async def test_binance_balance_quotes_open_and_incremental_history_are_projected_once(wire):
    from fd_paper_trading.paper_exchange.venue_accounts import _validate

    calls, handlers = wire
    binance_read(handlers)
    api = client()
    await api.identity()
    start = int(time.time()) - 120
    snapshot = await api.read(start)
    _validate(snapshot)
    assert snapshot["complete"] and not snapshot["positions"]
    assert snapshot["balances"][0] == {"asset": "BTC", "free": "0.1", "locked": "0.2", "total": "0.3", "price": "60000"}
    assert sorted(i["min_notional"] for i in snapshot["instruments"]) == ["5", "5"]
    assert sorted(e["status"] for e in snapshot["events"]) == ["filled"] * 4 + ["open"] * 2
    fills = [e for e in snapshot["events"] if e["kind"] == "fill"]
    assert all(e["order_id"] == "43" and e["fee"] == "-0.003" and e["fee_asset"] == "BTC" for e in fills)
    assert not any(c.method != "GET" for c in calls)
    for call in calls:
        if call.url.path.endswith(("/exchangeInfo", "/ticker/price")):
            assert "X-MBX-APIKEY" not in call.headers
        if call.url.path.endswith("/myTrades"):
            assert int(call.url.query["startTime"]) == start * 1000


async def test_advance_only_verified_history_and_incomplete_on_truncation(wire):
    _, handlers = wire
    binance_read(handlers)
    api = client()
    await api.identity()
    since = int(time.time()) - 8 * 86400
    result = await api.read(since)
    assert not result["complete"] and result["history_through"] == since + 7 * 86400 - 1
    fills = handlers["GET", "/api/v3/myTrades"]
    handlers["GET", "/api/v3/myTrades"] = lambda req: fills(req) * 1000
    await api.identity()
    result = await api.read(since)
    assert not result["complete"] and "history_through" not in result


def okx_read(handlers):
    now = str((int(time.time()) - 10) * 1000)

    def instrument(req):
        inst = req.url.query["instId"]
        return ok(dict(instType=req.url.query["instType"], instId=inst, state="live", tickSz="0.1", lotSz="1",
                       minSz="1", quoteCcy="USDT", baseCcy=inst[:3], ctType="linear", ctValCcy=inst[:3],
                       ctVal="0.01", ctMult="1", settleCcy="USDT"))

    def fills(req):
        query = req.url.query
        return ok(dict(instType=query["instType"], instId=query["instId"], side="sell", billId="7", ordId="8", fillSz="1",
                       fillPx="2100", ts=now, feeCcy="USDT", fee="-0.001",
                       subType="104" if query["instType"] == "SWAP" else "1"))

    handlers["GET", "/api/v5/account/balance"] = ok({"details": [
        dict(ccy="USDT", eq="1001.5", availBal="950", cashBal="1000"),
        dict(ccy="USDC", eq="12", availBal="12", cashBal="12"),
    ]})
    handlers["GET", "/api/v5/public/instruments"] = instrument
    handlers["GET", "/api/v5/market/ticker"] = lambda r: ok(dict(instId=r.url.query["instId"], last="2100"))
    handlers["GET", "/api/v5/public/mark-price"] = lambda r: ok(dict(instId=r.url.query["instId"], markPx="2101"))
    handlers["GET", "/api/v5/account/leverage-info"] = lambda r: ok(
        dict(instId=r.url.query["instId"], mgnMode=r.url.query["mgnMode"], posSide="net", lever="2"))
    handlers["GET", "/api/v5/account/positions"] = ok(dict(
        instId="ETH-USDT-SWAP", posSide="net", pos="-3", mgnMode="cross", lever="2", markPx="2101",
        mgnRatio="1.4", liqPx="2700",
    ))
    handlers["GET", "/api/v5/trade/orders-pending"] = ok()
    handlers["GET", "/api/v5/trade/orders-history"] = ok()
    handlers["GET", "/api/v5/trade/orders-history-archive"] = lambda r: ok(dict(
        instType=r.url.query["instType"], instId=r.url.query["instId"], side="buy", ordId="8", sz="1", px="2100",
        uTime=now, cTime=now, state="filled",
    ))
    handlers["GET", "/api/v5/trade/fills-history"] = fills
    handlers["GET", "/api/v5/account/bills-archive"] = lambda r: ok() if r.url.query.get("type") == "1" else ok(dict(
        instType="SWAP", instId=r.url.query["instId"], subType="173", billId="9", ts=now, balChg="0",
        pnl="-0.018", ccy="USDT",
    ))


async def test_okx_positions_leverage_fees_liquidation_and_funding(wire):
    from fd_paper_trading.paper_exchange.venue_accounts import _validate

    calls, handlers = wire
    okx_read(handlers)
    api = client("okx")
    await api.identity()
    data = await api.read(0)
    _validate(data)
    assert data["complete"] and len(data["instruments"]) == 6
    assert data["positions"] == [{
        "symbol": "ETHUSDT", "side": "SHORT", "quantity": "3", "leverage": "2", "mark_price": "2101",
        "margin_mode": "cross", "notional": "63.03", "margin_ratio": "1.4", "liquidation_price": "2700",
    }]
    assert data["balances"] == [
        dict(asset="USDT", free="950", locked="51.5", total="1001.5", cash="1000", price="1"),
        dict(asset="USDC", free="12", locked="0", total="12", cash="12", price=None),
    ]
    events = [e for e in data["events"] if e["symbol"] == "ETHUSDT" and e["product"] == "swap"]
    assert {e["kind"]: e["fee"] for e in events} == {"order": None, "funding": "-0.018", "liquidation": "-0.001"}
    assert all("order_id" not in e for e in events)
    fills = [e for e in data["events"] if e["kind"] == "fill"]
    assert len(fills) == 2 and all(e["order_id"] == "8" and e["fee"] == "-0.001" for e in fills)
    assert all(c.method == "GET" for c in calls)
    assert all("OK-ACCESS-KEY" not in c.headers for c in calls if "/public/" in c.url.path or "/market/" in c.url.path)


async def test_hedge_positions_remain_visible_but_are_not_offered_as_tradeable(wire):
    _, handlers = wire
    okx_read(handlers)
    handlers["GET", "/api/v5/account/config"] = ok({**OKX, "posMode": "long_short_mode"})
    api = client("okx")
    await api.identity()
    data = await api.read(0)
    assert data["positions"]
    assert {i["product"] for i in data["instruments"]} == {"spot"}


async def test_okx_canceled_without_fills_and_same_second_order_updates(wire):
    calls, handlers = wire
    okx_read(handlers)
    now = (int(time.time()) - 8) * 1000

    def order(request, oid, state, offset):
        inst = request.url.query
        return dict(instId=inst["instId"], instType=inst["instType"], ordId=oid, side="sell", sz="1",
                    px="2100", uTime=str(now + offset), cTime=str(now - 1000), state=state)

    handlers["GET", "/api/v5/trade/orders-pending"] = lambda r: ok(order(r, "7", "live", 100))
    handlers["GET", "/api/v5/trade/orders-history-archive"] = lambda r: ok(order(r, "7", "filled", 900))
    handlers["GET", "/api/v5/trade/orders-history"] = lambda r: ok(
        order(r, "7", "partially_filled", 600), order(r, "8", "canceled", 400),
    )
    api = client("okx")
    await api.identity()
    data = await api.read(0)
    orders = [e for e in data["events"] if e["kind"] == "order"]
    assert data["complete"] and len(orders) == 8
    assert all(e["status"] == ("filled" if e["id"] == "7" else "canceled") for e in orders)
    recent = [c for c in calls if c.url.path == "/api/v5/trade/orders-history"]
    assert len(recent) == 4 and all(c.headers.get("OK-ACCESS-SIGN") for c in recent)


@pytest.mark.parametrize("name", ["okx", "binance"])
async def test_wrong_host_or_simulation_header_is_stopped_after_sdk_signing(wire, monkeypatch, name):
    from pybotters.request import ClientRequest

    calls, _ = wire
    init = ClientRequest.__init__
    changed = False

    def tamper(request, *args, **kwargs):
        nonlocal changed
        init(request, *args, **kwargs)
        if name == "okx":
            request.headers["x-simulated-trading"] = "1"
        else:
            request.url = request.url.with_host("testnet.binance.vision")
        changed = True

    monkeypatch.setattr(ClientRequest, "__init__", tamper)
    with pytest.raises(VenueError, match="unavailable"):
        await client(name).identity()
    assert changed and not calls


async def test_unknown_uid_never_grants_a_capability(wire):
    _, handlers = wire
    handlers["GET", "/api/v3/account"] = {**ACCOUNT, "uid": "test-secret"}
    api = client()
    with pytest.raises(VenueError, match="auth"):
        await api.identity()
    with pytest.raises(VenueError, match="permissions"):
        await api.fetch(CID, "spot", "BTCUSDT")


@pytest.mark.parametrize("order_id", [None, "", "00", "018", -1, True, "arbitrary", "1" * 33])
def test_unverified_order_ids_never_link_a_fill_to_a_plan(order_id):
    from fd_paper_trading.paper_exchange.venue_client_read import _event

    row = dict(billId="7", tradeId="18", clOrdId="18", orderId="18", ordId=order_id, fillSz="1",
               fillPx="2100", ts="1700000000000", side="buy", feeCcy="BTC", fee="0.0001")
    event = _event(row, "BTCUSDT", "spot", "fill", False)
    assert "order_id" not in event and event["fee"] == "0.0001"


async def test_history_only_enriches_exact_legacy_fill_and_never_rebinds_it():
    from fd_paper_trading.paper_exchange.venue_accounts import Event, _history

    old = dict(id="7", kind="fill", product="spot", symbol="BTCUSDT", side="BUY", price="2000",
               quantity="0.1", fee="-0.0001", fee_asset="BTC", status="filled", at=1700000000)
    assert Event(**old).model_dump() == old
    row = SimpleNamespace(event_key="fill:spot:BTCUSDT:7", data=old)
    db = SimpleNamespace(scalars=AsyncMock(return_value=[row]))
    account = SimpleNamespace(owner=None, binding="fixture")
    updated = {**old, "order_id": "18"}
    assert not await _history(db, account, [Event(**{**updated, "fee": "0"})])
    assert row.data == old
    assert await _history(db, account, [Event(**updated)])
    assert not await _history(db, account, [Event(**old)])
    assert not await _history(db, account, [Event(**old, order_id="19")])
    assert row.data == updated
