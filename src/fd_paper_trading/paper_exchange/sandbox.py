"""Signed spot LIMIT orders on two fixed, simulated venues.

pybotters owns request signing. Only the dedicated testnet/demo credential
slots are populated. Never log a signed URL, a provider message or a balance.
"""

import hashlib
import re
from decimal import Decimal

from .order_wire import ProtocolError as SandboxError, Snapshot, _AMOUNT, _decode, require, send_order
from .venue_adapter import Adapter, Site
from .venue_markets import accepts, current_rules, read_markets
from .venue_http import request_json


def sandbox_adapter(venue: str) -> Adapter:
    try:
        return Adapter.sandbox(venue)
    except ValueError:
        raise SandboxError("site") from None


async def demo_public(site: Site, action: str, fields: dict) -> dict:
    require(action in ("clock", "instrument", "ticker") and isinstance(site, Site))
    route = {"instrument": "instruments", "ticker": "quotes"}.get(action, action)
    status, body = await request_json(Adapter("okx", site, True), {}, route, fields)
    return _decode(body, status, action, False)


class Sandbox:
    def __init__(self, venue: str, key: str, secret: str, passphrase: str = "", *,
                 adapter: Adapter | None = None, generation=""):
        require(venue in ("binance", "okx"))
        self._binance = venue == "binance"
        self.adapter = adapter or sandbox_adapter(venue)
        require(self.adapter.demo and self.adapter.venue == venue, "site")
        self.site = None if self._binance else self.adapter.site
        credentials = [key, secret] if self._binance else [key, secret, passphrase]
        if not all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,512}", s) for s in credentials):
            raise SandboxError("auth")
        self._apis = {self.adapter.slot: credentials}
        self._generation = generation

    async def _request(self, action: str, fields: dict) -> dict:
        route = "account" if action == "check" else action
        status, body = await request_json(self.adapter, self._apis, route, fields)
        return _decode(body, status, action, self._binance)

    def stream_key(self) -> str:
        fields = [self._generation, *self._apis[self.adapter.slot]]
        return hashlib.sha256("\0".join(fields).encode()).hexdigest()

    async def listen(self, notify) -> None:
        from .venue_socket import listen

        await listen(self.adapter, self._apis, None, notify)

    async def check(self, symbol: str) -> None:
        require(isinstance(symbol, str) and symbol in self.adapter.symbols)
        row = await self._request("check", {"omitZeroBalances": "true"} if self._binance else {"ccy": "USDT"})
        require(isinstance(row.get("balances" if self._binance else "details"), list))

    async def instruments(self) -> list[dict]:
        results = await read_markets(*(current_rules(self.adapter, s) for s in self.adapter.symbols))
        return [r for r in results if r]

    async def validate_order(self, symbol: str, quantity: str, price: str):
        # This operation runs after reserving the intent but before sending a
        # signed instruction. Failure here is definitive: nothing was submitted.
        try:
            rules = await current_rules(self.adapter, symbol)
            require(rules and accepts(rules, quantity, price), "rejected")
        except SandboxError:
            raise SandboxError("rejected") from None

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
        require(self.adapter.supports("spot", symbol), "unsupported")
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
