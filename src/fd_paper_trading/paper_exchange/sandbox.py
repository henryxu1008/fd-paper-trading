"""Signed spot LIMIT orders on two fixed, simulated venues.

pybotters owns request signing. Only the dedicated testnet/demo credential
slots are populated. Never log a signed URL, a provider message or a balance.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Snapshot:
    status: str
    venue_order_id: str
    filled: str | None = None


class SandboxError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_SYMBOLS = {"BTCUSDT": "BTC-USDT", "ETHUSDT": "ETH-USDT"}
_BINANCE = "https://testnet.binance.vision/api/v3"
# Global REST alias supported by pybotters. The demo header is mandatory,
# including on account and order lookups, since the origin is shared.
_OKX = "https://www.okx.com/api/v5"
_AMOUNT = re.compile(r"[0-9]{1,18}(?:\.[0-9]{1,18})?")
_BINANCE_STATES = {
    "NEW": "open", "PARTIALLY_FILLED": "partial", "FILLED": "filled", "CANCELED": "canceled",
    "EXPIRED": "canceled", "EXPIRED_IN_MATCH": "canceled", "REJECTED": "rejected", "PENDING_CANCEL": "cancel_pending",
}
_OKX_STATES = {
    "live": "open", "partially_filled": "partial", "filled": "filled",
    "canceled": "canceled", "mmp_canceled": "canceled",
}


def _require(condition) -> None:
    if not condition:
        raise SandboxError("unavailable")


def _snapshot(status: str, order_id, filled=None) -> Snapshot:
    _require(isinstance(order_id, (str, int)) and re.fullmatch(r"[1-9][0-9]{0,31}", str(order_id)))
    if filled is not None:
        _require(isinstance(filled, str) and _AMOUNT.fullmatch(filled))
    if status in ("filled", "partial"):
        _require(filled and Decimal(filled) > 0)
    return Snapshot(status, str(order_id), filled)


def _error(code: str, action: str, message=None) -> None:
    # Whitelist deterministic failures only. Duplicate IDs, timeouts, server
    # faults and unknown codes require reconciliation against the original ID.
    if code in {"-1002", "-1022", "-2014", "-2015", "50101", "50103", "50104", "50105", "50111", "50113", "50119"}:
        raise SandboxError("auth")
    if action == "fetch" and code in {"-2013", "51603"}:
        raise SandboxError("not_found")
    if action == "place" and code == "-2010" and message in (
        "Account has insufficient balance for requested action.", "Market is closed.",
    ):
        raise SandboxError("rejected")
    if action == "place" and code in {
        "-1013", "-1015", "-1100", "-1102", "-1111", "-1121",
        "51000", "51001", "51004", "51006", "51008", "51020", "51119", "51121",
    }:
        raise SandboxError("rejected")
    raise SandboxError("unavailable")


def _decode(body, status: int, action: str, binance: bool) -> dict:
    _require(isinstance(body, dict))
    if binance:
        if "code" in body:
            _require(type(body["code"]) is int and body["code"] < 0)
            _error(str(body["code"]), action, body.get("msg"))
        _require(status == 200)
        return body

    # OKX reports individual instruction errors separately from the HTTP
    # status and the envelope. Only one result may match a single request.
    rows = body.get("data")
    row = rows[0] if isinstance(rows, list) and len(rows) == 1 else None
    if isinstance(row, dict) and "sCode" in row and row["sCode"] != "0":
        _require(isinstance(row["sCode"], str) and row["sCode"].isdigit())
        _error(row["sCode"], action)
    if body.get("code") != "0":
        _require(isinstance(body.get("code"), str) and body["code"].isdigit())
        _error(body["code"], action)
    _require(status == 200 and isinstance(row, dict))
    return row


class Sandbox:
    def __init__(self, venue: str, key: str, secret: str, passphrase: str = ""):
        _require(venue in ("binance", "okx"))
        self._binance = venue == "binance"
        credentials = [key, secret] if self._binance else [key, secret, passphrase]
        if not all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,512}", s) for s in credentials):
            raise SandboxError("auth")
        self._apis = {"binancespot_testnet" if self._binance else "okx_demo": credentials}

    async def _request(self, action: str, fields: dict) -> dict:
        if self._binance:
            method = {"place": "POST", "cancel": "DELETE"}.get(action, "GET")
            url = _BINANCE + ("/account" if action == "check" else "/order")
            headers = {}
        else:
            method = "POST" if action in ("place", "cancel") else "GET"
            url = _OKX + {"check": "/account/balance", "cancel": "/trade/cancel-order"}.get(action, "/trade/order")
            headers = {"x-simulated-trading": "1"}

        async def guard(request, send):
            # Verify the final request after signing, before the socket opens.
            _require(request.method == method and str(request.url.with_query(None)) == url)
            if self._binance:
                _require(request.headers.get("X-MBX-APIKEY") and request.url.query.get("signature"))
            else:
                _require(request.headers.getall("x-simulated-trading", []) == ["1"])
                _require(request.headers.get("OK-ACCESS-SIGN"))
            return await send(request)

        try:
            import aiohttp
            import pybotters

            # A fresh session per operation, no proxy from the environment,
            # no redirects, no automatic POST retry or fallback venue.
            async with pybotters.Client(
                apis=self._apis, trust_env=False, middlewares=(guard,), timeout=aiohttp.ClientTimeout(total=8),
            ) as client:
                params = {"data": fields} if method == "POST" else {"params": fields}
                async with client.request(method, url, headers=headers, allow_redirects=False, **params) as response:
                    if response.status == 451:
                        raise SandboxError("restricted")
                    if response.status in (401, 403):
                        raise SandboxError("auth")
                    _require(response.status in (200, 400))
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(16384):
                        raw.extend(chunk)
                        _require(len(raw) <= 65536)
                    return _decode(json.loads(raw), response.status, action, self._binance)
        except SandboxError:
            raise
        except Exception:
            # SDK and HTTP exceptions can contain signed URLs and credentials.
            pass
        raise SandboxError("unavailable")

    async def check(self, symbol: str) -> None:
        _require(isinstance(symbol, str) and symbol in _SYMBOLS)
        row = await self._request("check", {"omitZeroBalances": "true"} if self._binance else {"ccy": "USDT"})
        _require(isinstance(row.get("balances" if self._binance else "details"), list))

    async def place(self, client_id: str, symbol: str, side: str, quantity: str, price: str) -> Snapshot:
        _require(side in ("BUY", "SELL"))
        for value in (quantity, price):
            _require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0)
        if self._binance:
            fields = dict(
                side=side, type="LIMIT", timeInForce="GTC", quantity=quantity, price=price, newOrderRespType="RESULT",
            )
        else:
            fields = dict(side=side.lower(), tdMode="cash", ordType="limit", sz=quantity, px=price)
        return await self._order("place", client_id, symbol, fields)

    async def fetch(self, client_id: str, symbol: str) -> Snapshot:
        return await self._order("fetch", client_id, symbol, {})

    async def cancel(self, client_id: str, symbol: str) -> Snapshot:
        return await self._order("cancel", client_id, symbol, {})

    async def _order(self, action: str, client_id: str, symbol: str, fields: dict) -> Snapshot:
        _require(isinstance(client_id, str) and re.fullmatch("[a-zA-Z0-9]{32}", client_id))
        _require(isinstance(symbol, str) and symbol in _SYMBOLS)
        if self._binance:
            return await self._binance_order(action, client_id, symbol, fields)

        instrument = _SYMBOLS[symbol]
        row = await self._request(action, {"instId": instrument, "clOrdId": client_id, **fields})
        _require(row.get("clOrdId") == client_id and row.get("instId", instrument) == instrument)
        if action != "fetch":
            # OKX acknowledges acceptance without returning instrument or
            # execution state. Only a lookup confirms fills or cancellation.
            _require(row.get("sCode") == "0")
            return _snapshot("open" if action == "place" else "cancel_pending", row.get("ordId"))
        _require(row.get("instId") == instrument and row.get("instType") == "SPOT")
        _require(row.get("tdMode", "cash") == "cash" and row.get("ordType", "limit") == "limit")
        state = row.get("state")
        _require(isinstance(state, str))
        return _snapshot(_OKX_STATES.get(state, "unknown"), row.get("ordId"), row.get("accFillSz"))

    async def _binance_order(self, action: str, client_id: str, symbol: str, fields: dict) -> Snapshot:
        # Cancellation replaces Binance's clientOrderId. Reserve a distinct,
        # deterministic ID so a lost cancel response can be recovered by GET.
        cancel_id = "C" + client_id
        fields["symbol"] = symbol
        if action == "place":
            fields["newClientOrderId"] = client_id
        else:
            fields["origClientOrderId"] = client_id
            if action == "cancel":
                fields["newClientOrderId"] = cancel_id
        expected = cancel_id if action == "cancel" else client_id
        try:
            row = await self._request(action, fields)
        except SandboxError as exc:
            if action != "fetch" or exc.code != "not_found":
                raise
            expected = cancel_id
            row = await self._request("fetch", {"symbol": symbol, "origClientOrderId": cancel_id})
        _require(row.get("symbol") == symbol and row.get("clientOrderId") == expected)
        _require(row.get("type", "LIMIT") == "LIMIT" and row.get("timeInForce", "GTC") == "GTC")
        if action == "cancel":
            _require(row.get("origClientOrderId") == client_id)
        state = row.get("status")
        _require(isinstance(state, str))
        status = _BINANCE_STATES.get(state, "unknown")
        if action == "cancel" and status not in ("filled", "canceled"):
            status = "cancel_pending"
        return _snapshot(status, row.get("orderId"), row.get("executedQty"))
