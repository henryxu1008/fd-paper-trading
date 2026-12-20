"""Shared signed REST transport. Only fixed operations may reach a pinned destination."""
import json

from .order_wire import ProtocolError, require
from .venue_adapter import Adapter

# No free-form endpoint or HTTP method, even for authenticated callers.
_BINANCE = {
    "permissions": "/sapi/v1/account/apiRestrictions",
    "account": "/api/v3/account",
    "instruments": "/api/v3/exchangeInfo",
    "quotes": "/api/v3/ticker/price",
    "open": "/api/v3/openOrders",
    "history": "/api/v3/allOrders",
    "fills": "/api/v3/myTrades",
    "deposits": "/sapi/v1/capital/deposit/hisrec",
    "withdrawals": "/sapi/v1/capital/withdraw/history",
    "transfers": "/sapi/v1/asset/transfer",
    "fetch": "/api/v3/order",
    "place": "/api/v3/order",
    "cancel": "/api/v3/order",
    "place_list": "/api/v3/orderList/oco",
    "fetch_list": "/api/v3/orderList",
    "cancel_list": "/api/v3/orderList",
    "amend": "/api/v3/order/amend/keepPriority",
}
_OKX = {
    "clock": "/api/v5/public/time",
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
    "place_algo": "/api/v5/trade/order-algo",
    "fetch_algo": "/api/v5/trade/order-algo",
    "cancel_algo": "/api/v5/trade/cancel-algos",
    "amend": "/api/v5/trade/amend-order",
}


_PUBLIC = {"instruments", "quotes", "marks", "clock"}
_DEMO = {"account", "instruments", "place", "fetch", "cancel"}


def _sign_okx(client, method, url, headers, fields):
    """Use the pinned pybotters OKX signer without changing its process-wide host registry."""
    from multidict import CIMultiDict
    from pybotters.auth import Auth
    from yarl import URL

    # pybotters 1.11 recognises only the legacy www and aws hosts. Pass the
    # final query and reuse the SDK's exact serialized body for transmission.
    target = URL(url).with_query(fields) if method == "GET" else URL(url)
    options = dict(headers=CIMultiDict(headers), session=client._session, data=fields if method == "POST" else None)
    Auth.okx((method, target), options)
    return dict(headers=options["headers"], auth=None, data=options["data"], params=fields if method == "GET" else None)


async def request_json(adapter: Adapter, apis: dict, action: str, fields: dict | list[dict]):
    binance = adapter.venue == "binance"
    routes = _BINANCE if binance else _OKX
    require(action in routes, "unsupported")
    if adapter.demo:
        require(action in _DEMO or (not binance and action in ("clock", "quotes", "permissions")), "unsupported")
    url = adapter.rest + routes[action]
    public = action in _PUBLIC
    require(not apis if public else set(apis) == {adapter.slot}, "auth")
    method = {"place": "POST", "cancel": "DELETE" if binance else "POST",
              "place_list": "POST", "cancel_list": "DELETE", "place_algo": "POST", "cancel_algo": "POST",
              "amend": "PUT" if binance else "POST"}.get(action, "GET")
    require(isinstance(fields, list) == (action == "cancel_algo"), "unsupported")
    simulated = adapter.demo and not binance
    headers = {"x-simulated-trading": "1"} if simulated else {}
    sent = False

    async def guard(request, send):
        nonlocal sent
        # Includes aiohttp's transparent retry of GET/DELETE on a broken connection.
        require(not sent and request.method == method and str(request.url.with_query(None)) == url)
        sent = True
        require(request.headers.getall("x-simulated-trading", []) == (["1"] if simulated else []))
        if public:
            require(not any(k.lower().startswith(("ok-access-", "x-mbx-")) for k in request.headers))
            require("signature" not in request.url.query)
        elif binance:
            require(request.headers.get("X-MBX-APIKEY") == apis[adapter.slot][0] and request.url.query.get("signature"))
        else:
            require(request.headers.get("OK-ACCESS-KEY") == apis[adapter.slot][0]
                    and request.headers.get("OK-ACCESS-SIGN") and request.headers.get("OK-ACCESS-TIMESTAMP")
                    and request.headers.get("OK-ACCESS-PASSPHRASE") == apis[adapter.slot][2])
        return await send(request)

    try:
        import aiohttp
        import pybotters

        async with pybotters.Client(
            apis=apis, trust_env=False, middlewares=(guard,),
            timeout=aiohttp.ClientTimeout(total=8 if adapter.demo else 7),
        ) as client:
            if public:
                params = dict(headers=headers, params=fields, auth=None)
            elif binance:
                params = {"data": fields} if method == "POST" else {"params": fields}
            else:
                params = _sign_okx(client, method, url, headers, fields)
            async with client.request(method, url, allow_redirects=False, **params) as response:
                if response.status == 451:
                    raise ProtocolError("restricted")
                if response.status in (401, 403):
                    raise ProtocolError("auth")
                require(response.status in (200, 400))
                maximum = 65_536 if adapter.demo else 2_097_152
                raw = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    raw.extend(chunk)
                    require(len(raw) <= maximum)
                return response.status, json.loads(raw)
    except ProtocolError:
        raise
    except Exception:
        # Do not chain exceptions containing credentials, signed URLs or raw responses.
        pass
    raise ProtocolError("unavailable")
