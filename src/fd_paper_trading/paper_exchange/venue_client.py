"""Single-account, single-operation client. Every instance starts without an execution grant."""

import re
import time
from copy import deepcopy
from decimal import Decimal

from .order_wire import ProtocolError, Snapshot, _AMOUNT, _instrument, send_order
from .venue_adapter import Adapter, okx_id
from .venue_client_transport import GrantExpired, Transport, VenueError, require
from .venue_markets import accepts, current_rules
from . import venue_native
from .venue_native_wire import amend_limit, native_order, read_limit, LimitReport, NativeReport


def _permissions(row: dict, write: bool) -> None:
    # Account.canTrade describes the user, not the API key. Verify the key's
    # actual restrictions before reading holdings or enabling spot execution.
    require(row.get("enableReading") is True and row.get("enableSpotAndMarginTrading") is write, "permissions")
    blocked = {
        "enableWithdrawals", "enableInternalTransfer", "permitsUniversalTransfer", "enableMargin",
        "enableFutures", "enableVanillaOptions", "enableFixApiTrade", "enablePortfolioMarginTrading",
    }
    allowed = {"enableReading", "enableSpotAndMarginTrading", "enableFixReadOnly"}
    require(all(row.get(k) is False for k in blocked), "permissions")
    require(not any(k.startswith(("enable", "permit")) and k not in allowed and v is not False
                    for k, v in row.items()), "permissions")


class VenueClient:
    def __init__(self, venue: str, key: str, secret: str, passphrase: str = "", *, adapter: Adapter | None = None):
        require(venue in ("okx", "binance"), "unsupported")
        credentials = [key, secret] if venue == "binance" else [key, secret, passphrase]
        require(all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,512}", s) for s in credentials), "auth")
        self._wire = Transport(venue, credentials, adapter)
        self._write: bool | None = None
        self._expires = 0
        self._account = {}
        self._prepared = None

    async def identity(self, write: bool = False) -> str:
        self._write = None
        self._account = {}
        self._balance_window = None
        self._prepared = None
        require(type(write) is bool, "permissions")
        permissions = await self._wire.request("permissions", {})
        if self._wire.binance:
            require(isinstance(permissions, dict), "permissions")
            _permissions(permissions, write)
            requested = int(time.time())
            row = await self._wire.request("account", {"omitZeroBalances": "true"})
            self._balance_window = requested, int(time.time())
            require(isinstance(row, dict) and row.get("accountType") == "SPOT", "unsupported")
            if write:
                require(row.get("canTrade") is True, "permissions")
        else:
            require(len(permissions) == 1 and isinstance(permissions[0], dict), "permissions")
            row = permissions[0]
            scopes = row.get("perm")
            required = {"read_only", "trade"} if write else {"read_only"}
            require(isinstance(scopes, str) and set(scopes.split(",")) == required, "permissions")
        uid = str(row.get("uid"))
        require(re.fullmatch(r"[1-9][0-9]{0,31}", uid), "auth")
        self._account = row
        self._write = write
        self._expires = time.monotonic() + 30
        return uid

    def _grant(self, write: bool | None) -> None:
        scope = self._write
        self._write = None
        if scope is None or (write is not None and write is not scope) or time.monotonic() >= self._expires:
            raise GrantExpired("permissions")

    async def listen(self, notify) -> None:
        from .venue_socket import listen

        self._grant(False)
        await listen(self._wire.adapter, self._wire._apis, str(self._account["uid"]), notify)

    async def read(self, since: int, *, history_symbols: tuple[str, ...] = ()) -> dict:
        from .venue_client_read import read_account

        self._grant(False)
        return await read_account(self._wire, self._account, since, history_symbols=history_symbols,
                                  balance_window=self._balance_window)

    async def preflight(self, fields: dict) -> dict | None:
        """Run every remote read before the service rechecks its local kill switch."""
        self._prepared = None
        require(self._write is True and time.monotonic() < self._expires, "permissions")
        fields = deepcopy(fields)
        product, symbol = fields.get("product"), fields.get("symbol")
        require(self._wire.adapter.supports(product, symbol), "unsupported")
        try:
            _instrument(product, symbol, self._wire.binance)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
        require(fields.get("side") in ("BUY", "SELL") and type(fields.get("reduce_only")) is bool, "unsupported")
        for key in ("price", "quantity", "leverage"):
            value = fields.get(key)
            require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0, "unsupported")
        require(fields.get("position_mode") == "net", "unsupported")
        require("native" not in fields or product == "spot", "unsupported")
        if product == "spot":
            require(fields.get("margin_mode") == "cash" and Decimal(fields["leverage"]) == 1
                    and not fields["reduce_only"], "unsupported")
            if not self._wire.binance:
                require(self._account.get("acctLv") in ("1", "2") and
                        self._account.get("enableSpotBorrow") is False, "unsupported")
        else:
            from .venue_client_read import leverage

            mode = fields.get("margin_mode")
            require(self._account.get("acctLv") == "2" and self._account.get("posMode") == "net_mode"
                    and mode in ("cross", "isolated"), "unsupported")
            if not fields["reduce_only"]:
                current = await leverage(self._wire, okx_id(symbol) + "-SWAP", mode)
                require(current and Decimal(current) == Decimal(fields["leverage"]), "conflict")
        # A stale public market must not prevent an emergency reduction.
        rules = None
        if not fields["reduce_only"]:
            try:
                rules = await current_rules(self._wire.adapter, symbol, product)
                require(rules and accepts(rules, fields["quantity"], fields["price"]), "conflict")
                if "native" in fields:
                    venue_native.feature(rules, fields["native"]["kind"])
                    if self._wire.binance:
                        quote = await self._wire.request("quotes", {"symbol": symbol})
                        require(isinstance(quote, dict) and quote.get("symbol") == symbol)
                        price = quote.get("price")
                    else:
                        inst = okx_id(symbol)
                        rows = await self._wire.request("quotes", {"instId": inst})
                        require(len(rows) == 1 and isinstance(rows[0], dict) and rows[0].get("instId") == inst)
                        price = rows[0].get("last")
                    require(isinstance(price, str) and _AMOUNT.fullmatch(price))
                    venue_native.validate(fields, dict(rules, mark_price=price))
            except ProtocolError as exc:
                raise VenueError("unsupported" if exc.code == "spec" else exc.code) from None
        self._prepared = fields
        self._features = frozenset((rules or {}).get("native", ()))
        return rules

    async def place(self, client_id: str, fields: dict) -> Snapshot | NativeReport:
        self._grant(True)
        prepared = self._prepared
        self._prepared = None
        require(prepared is not None and prepared == fields, "permissions")
        if "native" in prepared:
            return await self._native("place", client_id, prepared)
        return await self._order("place", client_id, prepared["product"], prepared["symbol"], prepared)

    async def manage_native(self, action: str, client_id: str, fields: dict, **links) -> NativeReport:
        require(action in ("fetch", "cancel"), "unsupported")
        self._grant(action == "cancel")
        return await self._native(action, client_id, fields, **links)

    async def _native(self, action, client_id, fields, **links):
        try:
            return await native_order(self._wire, action, client_id, fields, **links)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
        except VenueError:
            raise
        except Exception:
            pass
        raise VenueError("unconfirmed")

    async def amend(self, client_id, oid, request_id, fields, previous) -> LimitReport:
        self._grant(True)
        prepared = self._prepared
        self._prepared = None
        require(prepared is not None and prepared == fields, "permissions")
        if Decimal(fields["price"]) != Decimal(previous["price"]):
            require("amend_price" in self._features, "unsupported")
        if Decimal(fields["quantity"]) != Decimal(previous["quantity"]):
            require("amend_quantity" in self._features, "unsupported")
        try:
            return await amend_limit(self._wire, client_id, oid, request_id, fields, previous)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
        except VenueError:
            raise
        except Exception:
            pass
        raise VenueError("unconfirmed")

    async def amendment_status(self, fields, oid) -> LimitReport:
        self._grant(False)
        try:
            return await read_limit(self._wire, fields, oid)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None

    async def fetch(self, client_id: str, product: str, symbol: str, venue_order_id: str | None = None,
                    *, expected: dict | None = None) -> Snapshot:
        self._grant(None)
        if venue_order_id is None:
            require(expected and expected.get("symbol") == symbol and expected.get("product") == product, "unconfirmed")
        return await self._order("fetch", client_id, product, symbol, expected or {}, venue_order_id)

    async def cancel(self, client_id: str, product: str, symbol: str, venue_order_id: str | None = None) -> Snapshot:
        self._grant(True)
        require(venue_order_id is not None, "unconfirmed")
        return await self._order("cancel", client_id, product, symbol, {}, venue_order_id)

    async def _order(self, action: str, cid: str, product: str, symbol: str, order: dict,
                     venue_order_id: str | None = None) -> Snapshot:
        try:
            return await send_order(self._wire.request, self._wire.binance, action, cid, product, symbol, order,
                                    venue_order_id)
        except ProtocolError as exc:
            raise VenueError(exc.code) from None
