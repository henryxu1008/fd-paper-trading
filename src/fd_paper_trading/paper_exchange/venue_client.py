"""Single-account, single-operation client. Every instance starts without an execution grant."""

import re
import time
from decimal import Decimal

from .sandbox import SandboxError, Snapshot, _AMOUNT, _BINANCE_STATES, _OKX_STATES, _SYMBOLS, _snapshot
from .venue_client_transport import Transport, VenueError, require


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


def _instrument(product: str, symbol: str, binance: bool) -> str:
    require(isinstance(symbol, str) and symbol in _SYMBOLS, "unsupported")
    require(product == "spot" or (product == "swap" and not binance), "unsupported")
    return _SYMBOLS[symbol] + ("-SWAP" if product == "swap" else "")


def _receipt(state: str, identifier, filled=None) -> Snapshot:
    try:
        return _snapshot(state, identifier, filled)
    except SandboxError as exc:
        raise VenueError(exc.code) from None


def _recover(row: dict, order: dict, binance: bool) -> None:
    """Client IDs can be reused. Only bind an unacknowledged placement to a matching receipt."""
    submitted = order.get("created_at")
    created = str(row.get("time" if binance else "cTime"))
    require(type(submitted) is int and re.fullmatch(r"[0-9]{13}", created), "unconfirmed")
    # Allow 30s of venue clock skew, our 30s signing grant and a 7s request.
    require(submitted - 30 <= int(created) // 1000 <= submitted + 67, "unconfirmed")
    require(order.get("side") in ("BUY", "SELL"), "unconfirmed")
    require(row.get("side") == (order["side"] if binance else order["side"].lower()), "unconfirmed")
    for name, field in (("price", "price" if binance else "px"), ("quantity", "origQty" if binance else "sz")):
        value, expected = row.get(field), order.get(name)
        require(all(isinstance(n, str) and _AMOUNT.fullmatch(n) for n in (value, expected))
                and Decimal(value) == Decimal(expected) > 0, "unconfirmed")
    if not binance:
        require(row.get("tdMode") == order.get("margin_mode"), "unconfirmed")
        if order["product"] == "swap":
            reduce = order.get("reduce_only")
            require(type(reduce) is bool and row.get("reduceOnly") == str(reduce).lower(), "unconfirmed")


class VenueClient:
    def __init__(self, venue: str, key: str, secret: str, passphrase: str = ""):
        require(venue in ("okx", "binance"), "unsupported")
        credentials = [key, secret] if venue == "binance" else [key, secret, passphrase]
        require(all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,512}", s) for s in credentials), "auth")
        self._wire = Transport(venue, credentials)
        self._write: bool | None = None
        self._expires = 0
        self._account = {}
        self._prepared = None

    async def identity(self, write: bool = False) -> str:
        self._write = None
        self._account = {}
        self._prepared = None
        require(type(write) is bool, "permissions")
        permissions = await self._wire.request("permissions", {})
        if self._wire.binance:
            require(isinstance(permissions, dict), "permissions")
            _permissions(permissions, write)
            row = await self._wire.request("account", {"omitZeroBalances": "true"})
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
        require(scope is not None and (write is None or write is scope) and time.monotonic() < self._expires,
                "permissions")

    async def read(self, since: int) -> dict:
        from .venue_client_read import read_account

        self._grant(False)
        return await read_account(self._wire, self._account, since)

    async def preflight(self, fields: dict) -> None:
        """Run every remote read before the service rechecks its local kill switch."""
        self._prepared = None
        require(self._write is True and time.monotonic() < self._expires, "permissions")
        fields = dict(fields)
        product, symbol = fields.get("product"), fields.get("symbol")
        _instrument(product, symbol, self._wire.binance)
        require(fields.get("side") in ("BUY", "SELL") and type(fields.get("reduce_only")) is bool, "unsupported")
        for key in ("price", "quantity", "leverage"):
            value = fields.get(key)
            require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0, "unsupported")
        require(fields.get("position_mode") == "net", "unsupported")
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
                current = await leverage(self._wire, _SYMBOLS[symbol] + "-SWAP", mode)
                require(current and Decimal(current) == Decimal(fields["leverage"]), "conflict")
        self._prepared = fields

    async def place(self, client_id: str, fields: dict) -> Snapshot:
        self._grant(True)
        prepared = self._prepared
        self._prepared = None
        require(prepared is not None and prepared == fields, "permissions")
        return await self._order("place", client_id, prepared["product"], prepared["symbol"], prepared)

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
        require(isinstance(cid, str) and re.fullmatch(r"[a-zA-Z0-9]{32}", cid), "unsupported")
        if venue_order_id is not None:
            require(isinstance(venue_order_id, str) and re.fullmatch(r"[1-9][0-9]{0,31}", venue_order_id), "unconfirmed")
        inst = _instrument(product, symbol, self._wire.binance)
        if self._wire.binance:
            return await self._spot(action, cid, symbol, order, venue_order_id)

        fields = {"instId": inst, "ordId": venue_order_id} if venue_order_id else {"instId": inst, "clOrdId": cid}
        if action == "place":
            fields.update(tdMode=order["margin_mode"], side=order["side"].lower(), ordType="limit",
                          px=order["price"], sz=order["quantity"])
            if product == "swap":
                fields.update(posSide="net", reduceOnly=order["reduce_only"])
        row = await self._wire.request(action, fields)
        require(row.get("instId", inst) == inst)
        require(row.get("ordId") == venue_order_id if venue_order_id else row.get("clOrdId") == cid)
        if action != "fetch":
            require(row.get("sCode") == "0")
            return _receipt("open" if action == "place" else "cancel_pending", row.get("ordId"))
        require(row.get("instId") == inst and row.get("instType") == product.upper() and row.get("ordType") == "limit")
        if product == "swap":
            require(row.get("tdMode") in ("cross", "isolated") and row.get("posSide") == "net")
        else:
            require(row.get("tdMode") == "cash")
        if venue_order_id is None:
            _recover(row, order, False)
        require(isinstance(row.get("state"), str))
        return _receipt(_OKX_STATES.get(row["state"], "unknown"), row.get("ordId"), row.get("accFillSz"))

    async def _spot(self, action: str, cid: str, symbol: str, order: dict, venue_order_id: str | None) -> Snapshot:
        fields = {"symbol": symbol}
        if action == "place":
            fields.update(newClientOrderId=cid, type="LIMIT", timeInForce="GTC", newOrderRespType="RESULT",
                          side=order["side"], price=order["price"], quantity=order["quantity"])
        elif venue_order_id:
            # Binance replaces clientOrderId on cancellation, including through its website.
            fields["orderId"] = venue_order_id
        else:
            fields["origClientOrderId"] = cid
        row = await self._wire.request(action, fields)
        require(row.get("symbol") == symbol)
        require(str(row.get("orderId")) == venue_order_id if venue_order_id else row.get("clientOrderId") == cid)
        require(row.get("type") == "LIMIT" and row.get("timeInForce") == "GTC")
        if action == "fetch" and venue_order_id is None:
            _recover(row, order, True)
        require(isinstance(row.get("status"), str))
        status = _BINANCE_STATES.get(row["status"], "unknown")
        if action == "cancel" and status not in ("canceled", "filled"):
            status = "cancel_pending"
        return _receipt(status, row.get("orderId"), row.get("executedQty"))
