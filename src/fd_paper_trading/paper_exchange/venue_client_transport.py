"""Fixed production REST surface. Credentials and upstream diagnostics stay inside this module."""

import json

from .order_wire import ProtocolError, _decode


class VenueError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def require(condition, code="unavailable") -> None:
    if not condition:
        raise VenueError(code)


# No free-form endpoint or HTTP method, even for authenticated callers.
_BINANCE = {
    "permissions": "/sapi/v1/account/apiRestrictions",
    "account": "/api/v3/account",
    "instruments": "/api/v3/exchangeInfo",
    "quotes": "/api/v3/ticker/price",
    "open": "/api/v3/openOrders",
    "history": "/api/v3/allOrders",
    "fills": "/api/v3/myTrades",
    "fetch": "/api/v3/order",
    "place": "/api/v3/order",
    "cancel": "/api/v3/order",
}
_OKX = {
    "permissions": "/api/v5/account/config",
    "account": "/api/v5/account/balance",
    "positions": "/api/v5/account/positions",
    "leverage": "/api/v5/account/leverage-info",
    "instruments": "/api/v5/public/instruments",
    "quotes": "/api/v5/market/ticker",
    "marks": "/api/v5/public/mark-price",
    "open": "/api/v5/trade/orders-pending",
    "history": "/api/v5/trade/orders-history-archive",
    "recent": "/api/v5/trade/orders-history",
    "fills": "/api/v5/trade/fills-history",
    "bills": "/api/v5/account/bills-archive",
    "fetch": "/api/v5/trade/order",
    "place": "/api/v5/trade/order",
    "cancel": "/api/v5/trade/cancel-order",
}


def _result(action: str, status: int, data, binance: bool):
    if action in ("place", "fetch", "cancel") or (binance and isinstance(data, dict) and "code" in data):
        # Same wire envelopes as the test venues. Keep only typed error categories.
        try:
            return _decode(data, status, action, binance)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
    if binance:
        require(status == 200)
        return data
    require(isinstance(data, dict))
    if data.get("code") in ("50101", "50103", "50104", "50105", "50111", "50113", "50119"):
        raise VenueError("auth")
    if data.get("code") == "50120":
        raise VenueError("permissions")
    require(status == 200 and data.get("code") == "0" and isinstance(data.get("data"), list))
    return data["data"]


class Transport:
    def __init__(self, venue: str, credentials: list[str]):
        self.binance = venue == "binance"
        self._apis = {venue: credentials}

    async def request(self, action: str, fields: dict):
        public = action in ("instruments", "marks", "quotes")
        if self.binance:
            url = "https://api.binance.com" + _BINANCE[action]
            method = {"place": "POST", "cancel": "DELETE"}.get(action, "GET")
        else:
            url = "https://www.okx.com" + _OKX[action]
            method = "POST" if action in ("place", "cancel") else "GET"

        # aiohttp can replay idempotent methods after a disconnect. Stop even
        # DELETE from being sent twice. The owner must reconcile a lost reply.
        sent = False

        async def guard(request, send):
            nonlocal sent
            require(not sent and request.method == method and str(request.url.with_query(None)) == url)
            sent = True
            require("x-simulated-trading" not in request.headers)
            if not public:
                if self.binance:
                    require(request.headers.get("X-MBX-APIKEY") and request.url.query.get("signature"))
                else:
                    require(request.headers.get("OK-ACCESS-KEY") and request.headers.get("OK-ACCESS-SIGN"))
            return await send(request)

        try:
            import aiohttp
            import pybotters

            async with pybotters.Client(
                apis={} if public else self._apis, trust_env=False, middlewares=(guard,),
                timeout=aiohttp.ClientTimeout(total=7),
            ) as client:
                params = {"data": fields} if method == "POST" else {"params": fields}
                async with client.request(method, url, allow_redirects=False, **params) as response:
                    if response.status == 451:
                        raise VenueError("restricted")
                    if response.status in (401, 403):
                        raise VenueError("auth")
                    require(response.status in (200, 400))
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        raw.extend(chunk)
                        require(len(raw) <= 2_097_152)
                    return _result(action, response.status, json.loads(raw), self.binance)
        except VenueError:
            raise
        except Exception:
            # SDK errors can embed a signed URL or authentication headers.
            pass
        raise VenueError("unavailable")
