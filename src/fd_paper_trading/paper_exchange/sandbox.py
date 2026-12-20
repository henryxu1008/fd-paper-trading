"""Signed spot LIMIT orders on two fixed, simulated venues.

pybotters owns request signing. Only the dedicated testnet/demo credential
slots are populated. Never log a signed URL, a provider message or a balance.
"""

import json
import re
from decimal import Decimal

from .demo_site import DemoSite
from .order_wire import ProtocolError as SandboxError, Snapshot, _AMOUNT, _SYMBOLS, _decode, require, send_order

_BINANCE = "https://testnet.binance.vision/api/v3"
_OKX_PATHS = {
    "clock": "/public/time", "instrument": "/public/instruments", "ticker": "/market/ticker",
    "check": "/account/balance", "permissions": "/account/config",
    "place": "/trade/order", "fetch": "/trade/order", "cancel": "/trade/cancel-order",
}
_PUBLIC = ("clock", "instrument", "ticker")


def _sign_demo(client, method, url, headers, fields):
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


async def _request(binance: bool, apis: dict, action: str, fields: dict, site: DemoSite | None) -> dict:
    public = action in _PUBLIC
    require(public == (not apis))
    if binance:
        require(site is None and action in ("check", "place", "fetch", "cancel"))
        method = {"place": "POST", "cancel": "DELETE"}.get(action, "GET")
        url = _BINANCE + ("/account" if action == "check" else "/order")
        headers = {}
    else:
        require(isinstance(site, DemoSite) and action in _OKX_PATHS)
        method = "POST" if action in ("place", "cancel") else "GET"
        url = site.rest + _OKX_PATHS[action]
        headers = {"x-simulated-trading": "1"}

    sent = False

    async def guard(request, send):
        nonlocal sent
        # Check the final request after SDK signing, including any HTTP retry.
        require(not sent and request.method == method and str(request.url.with_query(None)) == url)
        sent = True
        if binance:
            require(request.headers.get("X-MBX-APIKEY") and request.url.query.get("signature"))
        else:
            require(request.headers.getall("x-simulated-trading", []) == ["1"])
            if public:
                require(not any(k.lower().startswith("ok-access-") for k in request.headers))
            else:
                require(request.headers.get("OK-ACCESS-KEY") == apis["okx_demo"][0]
                        and request.headers.get("OK-ACCESS-SIGN") and request.headers.get("OK-ACCESS-TIMESTAMP")
                        and request.headers.get("OK-ACCESS-PASSPHRASE") == apis["okx_demo"][2])
        return await send(request)

    try:
        import aiohttp
        import pybotters

        async with pybotters.Client(
            apis=apis, trust_env=False, middlewares=(guard,), timeout=aiohttp.ClientTimeout(total=8),
        ) as client:
            if binance:
                params = {"data": fields} if method == "POST" else {"params": fields}
            elif public:
                params = dict(headers=headers, params=fields, auth=None)
            else:
                params = _sign_demo(client, method, url, headers, fields)
            async with client.request(method, url, allow_redirects=False, **params) as response:
                if response.status == 451:
                    raise SandboxError("restricted")
                if response.status in (401, 403):
                    raise SandboxError("auth")
                require(response.status in (200, 400))
                raw = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    raw.extend(chunk)
                    require(len(raw) <= 65536)
                return _decode(json.loads(raw), response.status, action, binance)
    except SandboxError:
        raise
    except Exception:
        # SDK and HTTP exceptions can contain signed URLs and credentials.
        pass
    raise SandboxError("unavailable")


async def demo_public(site: DemoSite, action: str, fields: dict) -> dict:
    require(action in _PUBLIC)
    return await _request(False, {}, action, fields, site)


class Sandbox:
    def __init__(self, venue: str, key: str, secret: str, passphrase: str = ""):
        require(venue in ("binance", "okx"))
        self._binance = venue == "binance"
        self.site = None if self._binance else DemoSite.configured()
        credentials = [key, secret] if self._binance else [key, secret, passphrase]
        if not all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,512}", s) for s in credentials):
            raise SandboxError("auth")
        self._apis = {"binancespot_testnet" if self._binance else "okx_demo": credentials}

    async def _request(self, action: str, fields: dict) -> dict:
        return await _request(self._binance, self._apis, action, fields, self.site)

    async def check(self, symbol: str) -> None:
        require(isinstance(symbol, str) and symbol in _SYMBOLS)
        row = await self._request("check", {"omitZeroBalances": "true"} if self._binance else {"ccy": "USDT"})
        require(isinstance(row.get("balances" if self._binance else "details"), list))

    async def demo_account(self, cost: Decimal) -> None:
        """Only attest usable cash and permissions. Never expose UID, credentials or balances."""
        require(not self._binance, "unsupported")
        config = await self._request("permissions", {})
        scopes = config.get("perm")
        require(isinstance(scopes, str) and set(scopes.split(",")) == {"read_only", "trade"}, "permissions")
        require(config.get("acctLv") in ("1", "2") and config.get("enableSpotBorrow") is False
                and config.get("autoLoan") is False, "mode")
        account = await self._request("check", {"ccy": "USDT"})
        details = account.get("details")
        require(isinstance(details, list) and len(details) == 1 and isinstance(details[0], dict), "funds")
        available = details[0].get("availBal")
        require(details[0].get("ccy") == "USDT" and isinstance(available, str)
                and _AMOUNT.fullmatch(available) and Decimal(available) >= cost, "funds")

    async def place(self, client_id: str, symbol: str, side: str, quantity: str, price: str,
                    *, post_only=False) -> Snapshot:
        require(side in ("BUY", "SELL"))
        for value in (quantity, price):
            require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0)
        order = dict(side=side, quantity=quantity, price=price, margin_mode="cash")
        return await send_order(self._request, self._binance, "place", client_id, "spot", symbol, order,
                                demo_post_only=post_only)

    async def fetch(self, client_id: str, symbol: str, venue_order_id: str | None = None, *,
                    expected: dict | None = None, post_only=False) -> Snapshot:
        return await send_order(self._request, self._binance, "fetch", client_id, "spot", symbol, expected or {},
                                venue_order_id, demo_post_only=post_only)

    async def cancel(self, client_id: str, symbol: str, venue_order_id: str | None = None) -> Snapshot:
        return await send_order(self._request, self._binance, "cancel", client_id, "spot", symbol, {}, venue_order_id)
