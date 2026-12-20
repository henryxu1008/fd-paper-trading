"""Exercise the SDK's real request signing with an in-memory final transport."""

import base64
import hmac
import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import aiohttp
import pytest

from fd_paper_trading.paper_exchange.sandbox import Sandbox, SandboxError, Snapshot

CID = "abc01234" * 4
BINANCE = "https://testnet.binance.vision/api/v3"
OKX = "https://openapi.okx.com/api/v5"
ORDER = {"symbol": "BTCUSDT", "orderId": 123, "clientOrderId": CID, "status": "NEW", "type": "LIMIT", "timeInForce": "GTC", "executedQty": "0"}
CANCELED = {**ORDER, "clientOrderId": "C" + CID, "status": "CANCELED", "executedQty": "0.002"}
ACK = {"ordId": "123", "clOrdId": CID, "sCode": "0"}


def venue(name):
    return Sandbox(name, "demo-key", "demo-secret", "demo-passphrase")


@pytest.fixture
def wire(monkeypatch):
    monkeypatch.delenv("FD_SANDBOX_OKX_SITE", raising=False)
    calls, replies = [], []
    init = aiohttp.ClientSession.__init__

    async def intercept(request, handler):
        calls.append(request)
        if not replies:
            pytest.fail("Unexpected network request")
        result = replies.pop(0)
        if isinstance(result, Exception):
            raise result
        status, data = result if isinstance(result, tuple) else (200, result)
        response = MagicMock(status=status, connection=None, _raw_cookie_headers=None)
        response.headers = {"Location": "https://api.binance.com/api/v3/order"}
        response.__aenter__.return_value = response

        async def chunks(size):
            payload = data if isinstance(data, bytes) else json.dumps(data).encode()
            for offset in range(0, len(payload), size):
                yield payload[offset:offset + size]

        response.content.iter_chunked = chunks
        return response

    def setup(self, **kwargs):
        kwargs["middlewares"] = (*kwargs.get("middlewares", ()), intercept)
        init(self, **kwargs)

    monkeypatch.setattr(aiohttp.ClientSession, "__init__", setup)
    return calls, replies


async def test_binance_spot_testnet_signed_requests_and_immutable_cancel_id(wire):
    calls, replies = wire
    replies.extend([
        {"balances": []}, ORDER, {**ORDER, "status": "PARTIALLY_FILLED", "executedQty": "0.002"},
        {**CANCELED, "origClientOrderId": CID},
    ])
    api = venue("binance")
    assert await api.check("BTCUSDT") is None
    assert await api.place(CID, "BTCUSDT", "BUY", "0.004", "12345.67") == Snapshot("open", "123", "0")
    assert await api.fetch(CID, "BTCUSDT", "123") == Snapshot("partial", "123", "0.002")
    assert await api.cancel(CID, "BTCUSDT", "123") == Snapshot("canceled", "123", "0.002")
    assert [c.method for c in calls] == ["GET", "POST", "GET", "DELETE"]
    assert [str(c.url.with_query(None)) for c in calls] == [BINANCE + "/account"] + [BINANCE + "/order"] * 3
    for call in calls:
        assert call.headers["X-MBX-APIKEY"] == "demo-key"
        assert len(call.url.query["signature"]) == 64 and call.url.query["timestamp"]
        assert "demo-" not in str(call.url)
    assert parse_qs(calls[1].body.decode()) == {
        "newClientOrderId": [CID], "symbol": ["BTCUSDT"], "type": ["LIMIT"], "timeInForce": ["GTC"],
        "side": ["BUY"], "quantity": ["0.004"], "price": ["12345.67"], "newOrderRespType": ["RESULT"],
    }
    for call in calls[2:]:
        assert call.url.query["orderId"] == "123"
        assert "origClientOrderId" not in call.url.query


async def test_binance_recovers_external_cancel_by_id_and_never_falls_back_to_reused_client_id(wire):
    calls, replies = wire
    missing = (400, {"code": -2013})
    replies.extend([TimeoutError(), {**CANCELED, "clientOrderId": "exchange-web"}, missing, {**ORDER, "orderId": 987}])
    api = venue("binance")
    with pytest.raises(SandboxError, match="unavailable"):
        await api.cancel(CID, "BTCUSDT", "123")
    assert await api.fetch(CID, "BTCUSDT", "123") == Snapshot("canceled", "123", "0.002")
    with pytest.raises(SandboxError, match="not_found"):
        await api.fetch(CID, "BTCUSDT", "123")
    with pytest.raises(SandboxError, match="unavailable"):
        await api.fetch(CID, "BTCUSDT", "123")
    with pytest.raises(SandboxError, match="unconfirmed"):
        await api.cancel(CID, "BTCUSDT")
    assert [c.method for c in calls] == ["DELETE"] + ["GET"] * 3
    assert all(c.url.query["orderId"] == "123" for c in calls)


async def test_okx_cash_only_demo_headers_for_every_request_and_cancel_ack_is_pending(wire):
    calls, replies = wire
    detail = {"ordId": "123", "instType": "SPOT", "instId": "ETH-USDT", "ordType": "limit", "tdMode": "cash", "clOrdId": CID, "accFillSz": "0.01"}
    replies.extend({"code": "0", "data": [row]} for row in [
        {"details": []}, ACK, {**detail, "state": "partially_filled"}, ACK,
        {**detail, "state": "filled", "accFillSz": "0.1"},
    ])
    api = venue("okx")
    assert await api.check("ETHUSDT") is None
    assert await api.place(CID, "ETHUSDT", "SELL", "0.1", "1000") == Snapshot("open", "123")
    assert await api.fetch(CID, "ETHUSDT", "123") == Snapshot("partial", "123", "0.01")
    assert await api.cancel(CID, "ETHUSDT", "123") == Snapshot("cancel_pending", "123")
    assert await api.fetch(CID, "ETHUSDT", "123") == Snapshot("filled", "123", "0.1")
    assert [c.method for c in calls] == ["GET", "POST", "GET", "POST", "GET"]
    assert [str(c.url.with_query(None)) for c in calls] == [OKX + path for path in [
        "/account/balance", "/trade/order", "/trade/order", "/trade/cancel-order", "/trade/order",
    ]]
    for call in calls:
        assert call.headers["x-simulated-trading"] == "1"
        assert call.headers["OK-ACCESS-KEY"] == "demo-key"
        assert call.headers["OK-ACCESS-PASSPHRASE"] == "demo-passphrase"
        # Verify the SDK signed the bytes that actually reached the transport,
        # including the GET query or the serialized POST body.
        prefix = call.headers["OK-ACCESS-TIMESTAMP"] + call.method + call.url.raw_path_qs
        message = (prefix + (call.body.decode() if call.body is not None else "")).encode()
        assert base64.b64decode(call.headers["OK-ACCESS-SIGN"]) == hmac.digest(b"demo-secret", message, "sha256")
    match = {"instId": "ETH-USDT", "clOrdId": CID}
    assert json.loads(calls[1].body.decode()) == {
        **match, "tdMode": "cash", "side": "sell", "ordType": "limit", "sz": "0.1", "px": "1000",
    }
    assert dict(calls[2].url.query) == json.loads(calls[3].body.decode()) == {"instId": "ETH-USDT", "ordId": "123"}


@pytest.mark.parametrize("name,reply,code", [
    ("binance", (400, {"code": -1013, "msg": "demo-secret"}), "rejected"),
    ("binance", (400, {"code": -2010, "msg": "Account has insufficient balance for requested action."}), "rejected"),
    ("binance", (400, {"code": -2010, "msg": "Duplicate order sent."}), "unavailable"),
    ("binance", (500, {"code": -1013}), "unavailable"),
    ("binance", aiohttp.ServerDisconnectedError("demo-secret"), "unavailable"),
    ("binance", (307, ORDER), "unavailable"),
    ("binance", (451, b"Location unavailable"), "restricted"),
    ("okx", (401, b"demo-passphrase"), "auth"),
    ("okx", {"code": "1", "data": [{"sCode": "51008", "sMsg": "demo-key"}]}, "rejected"),
    ("okx", {"code": "0", "data": [{**ACK, "sCode": "51016"}]}, "unavailable"),
    ("okx", {"code": "0", "data": [{**ACK, "ordId": "demo-secret"}]}, "unavailable"),
    ("okx", {"code": "0", "data": [ACK, ACK]}, "unavailable"),
    ("okx", (302, {"code": "0", "data": [ACK]}), "unavailable"),
    pytest.param("okx", b" " * 65536 + json.dumps({"code": "0", "data": [ACK]}).encode(), "unavailable", id="oversized"),
])
async def test_place_is_sent_once_and_never_echoes_untrusted_bodies_or_credentials(wire, name, reply, code, caplog):
    calls, replies = wire
    replies.append(reply)
    api = venue(name)
    with pytest.raises(SandboxError) as error:
        await api.place(CID, "BTCUSDT", "BUY", "0.004", "40000")
    assert error.value.code == str(error.value) == code
    assert error.value.__context__ is None
    assert "demo-" not in caplog.text + repr(api)
    assert len(calls) == 1


@pytest.mark.parametrize("name,reply,code", [
    ("okx", {"code": "51603"}, "not_found"),
    ("okx", {"code": "50101"}, "auth"),
    ("binance", {**ORDER, "symbol": "ETHUSDT"}, "unavailable"),
    ("binance", {**ORDER, "clientOrderId": "other"}, "unavailable"),
    ("okx", {"code": "0", "data": [{**ACK, "state": "live", "instId": "BTC-USDT", "instType": "SWAP"}]}, "unavailable"),
    ("okx", {"code": "0", "data": [{**ACK, "state": "live", "instId": "ETH-USDT", "instType": "SPOT"}]}, "unavailable"),
])
async def test_missing_and_unrelated_orders_do_not_confirm_state(wire, name, reply, code):
    calls, replies = wire
    replies.append(reply)
    with pytest.raises(SandboxError) as error:
        await venue(name).fetch(CID, "BTCUSDT")
    assert error.value.code == code
    assert len(calls) == 1


@pytest.mark.parametrize("amount", ["NaN", "-1", "Infinity", "1e3", 1])
async def test_known_order_id_cannot_bypass_quantity_validation(wire, amount):
    _, replies = wire
    replies.append({**ORDER, "executedQty": amount})
    with pytest.raises(SandboxError) as error:
        await venue("binance").fetch(CID, "BTCUSDT", "123")
    assert error.value.code == "unavailable"


async def test_invalid_venue_credentials_symbols_and_order_fields_are_rejected_before_transport(wire):
    calls, _ = wire
    with pytest.raises(SandboxError):
        venue("production")
    with pytest.raises(SandboxError):
        Sandbox("okx", "key", "secret")
    with pytest.raises(SandboxError):
        await venue("okx").fetch(CID, "BTC-USDT-SWAP")
    with pytest.raises(SandboxError):
        await venue("binance").cancel("bad", "BTCUSDT")
    with pytest.raises(SandboxError):
        await venue("binance").place(CID, "BTCUSDT", "BUY", "-1", "1")
    assert not calls


@pytest.mark.parametrize("name", ["binance", "okx"])
async def test_signed_request_guard_fails_closed_on_sdk_routing_regression(wire, monkeypatch, name):
    from pybotters.request import ClientRequest

    init = ClientRequest.__init__
    changed = False

    def mutate(request, *args, **kwargs):
        nonlocal changed
        init(request, *args, **kwargs)
        if name == "okx":
            request.headers.pop("x-simulated-trading")
        else:
            request.url = request.url.with_host("api.binance.com")
        changed = True

    monkeypatch.setattr(ClientRequest, "__init__", mutate)
    with pytest.raises(SandboxError, match="unavailable"):
        await venue(name).place(CID, "BTCUSDT", "BUY", "0.01", "1000")
    assert changed and not wire[0]


@pytest.mark.parametrize("site", ["", "US", "www.okx.com", "https://us.okx.com", "other"])
async def test_unknown_site_never_falls_back_or_uses_a_custom_host(wire, monkeypatch, site):
    from fd_paper_trading.paper_exchange.demo_probe import probe

    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", site)
    with pytest.raises(SandboxError, match="site"):
        venue("okx")
    with pytest.raises(SandboxError, match="site"):
        await probe()
    assert not wire[0]


async def test_site_is_pinned_without_mutating_other_pybotters_clients(wire, monkeypatch):
    from pybotters.auth import Hosts

    registered = Hosts.items.copy()
    calls, replies = wire
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "us")
    us = venue("okx")
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "eea")
    eu = venue("okx")
    row = {"code": "0", "data": [{"details": []}]}
    replies.extend([row, row, (302, row)])
    await us.check("BTCUSDT")
    await eu.check("BTCUSDT")
    with pytest.raises(SandboxError, match="unavailable"):
        await us.check("BTCUSDT")
    assert [r.url.host for r in calls] == ["us.okx.com", "eea.okx.com", "us.okx.com"]
    assert not replies and all(r.headers["x-simulated-trading"] == "1" for r in calls)
    assert Hosts.items == registered
