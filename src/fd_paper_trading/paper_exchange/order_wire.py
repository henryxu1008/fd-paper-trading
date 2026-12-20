"""Venue order protocol shared by demo and live transports. No credentials or endpoint selection."""
import re
from dataclasses import dataclass
from decimal import Decimal

from .venue_adapter import SWAPS, SYMBOL_PATTERN, okx_id


@dataclass(frozen=True)
class Snapshot:
    status: str
    venue_order_id: str
    filled: str | None = None


class ProtocolError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_AMOUNT = re.compile(r"[0-9]{1,18}(?:\.[0-9]{1,18})?")
_BINANCE_STATES = {
    "NEW": "open", "PARTIALLY_FILLED": "partial", "FILLED": "filled", "CANCELED": "canceled",
    "EXPIRED": "canceled", "EXPIRED_IN_MATCH": "canceled", "REJECTED": "rejected", "PENDING_CANCEL": "cancel_pending",
}
_OKX_STATES = {
    "live": "open", "partially_filled": "partial", "filled": "filled",
    "canceled": "canceled", "mmp_canceled": "canceled",
}


def require(condition, code="unavailable") -> None:
    if not condition:
        raise ProtocolError(code)


def _snapshot(status: str, order_id, filled=None) -> Snapshot:
    require(isinstance(order_id, (str, int)) and re.fullmatch(r"[1-9][0-9]{0,31}", str(order_id)))
    if filled is not None:
        require(isinstance(filled, str) and _AMOUNT.fullmatch(filled))
    if status in ("filled", "partial"):
        require(filled and Decimal(filled) > 0)
    return Snapshot(status, str(order_id), filled)


def _error(code: str, action: str, message=None) -> None:
    # Whitelist deterministic failures only. Duplicate IDs, timeouts, server
    # faults and unknown codes require reconciliation against the original ID.
    if code in {"-1002", "-1022", "-2014", "-2015", "50101", "50103", "50104", "50105", "50111", "50113", "50119"}:
        raise ProtocolError("auth")
    if action == "fetch" and code in {"-2013", "51603"}:
        raise ProtocolError("not_found")
    if action == "place" and code == "-2010" and message in (
        "Account has insufficient balance for requested action.", "Market is closed.",
    ):
        raise ProtocolError("rejected")
    if action == "place" and code in {
        "-1013", "-1015", "-1100", "-1102", "-1111", "-1121",
        "51000", "51001", "51004", "51006", "51008", "51020", "51119", "51121",
    }:
        raise ProtocolError("rejected")
    raise ProtocolError("unavailable")


def _decode(body, status: int, action: str, binance: bool) -> dict:
    require(isinstance(body, dict))
    if binance:
        if "code" in body:
            require(type(body["code"]) is int and body["code"] < 0)
            _error(str(body["code"]), action, body.get("msg"))
        require(status == 200)
        return body

    # OKX reports individual instruction errors separately from the HTTP
    # status and the envelope. Only one result may match a single request.
    rows = body.get("data")
    row = rows[0] if isinstance(rows, list) and len(rows) == 1 else None
    if isinstance(row, dict) and "sCode" in row and row["sCode"] != "0":
        require(isinstance(row["sCode"], str) and row["sCode"].isdigit())
        _error(row["sCode"], action)
    if body.get("code") != "0":
        require(isinstance(body.get("code"), str) and body["code"].isdigit())
        _error(body["code"], action)
    require(status == 200 and isinstance(row, dict))
    return row


def _instrument(product: str, symbol: str, binance: bool) -> str:
    # Fetch and cancel must still work after a market is removed from the
    # configured watchlist. Only placement requires the current capability.
    require(isinstance(symbol, str) and re.fullmatch(SYMBOL_PATTERN, symbol) and symbol != "USDTUSDT", "unsupported")
    require(product == "spot" or (product == "swap" and not binance and symbol in SWAPS), "unsupported")
    return okx_id(symbol) + ("-SWAP" if product == "swap" else "")


def check_creation(row: dict, submitted: int, binance: bool) -> None:
    created = str(row.get("time" if binance else "cTime"))
    require(type(submitted) is int and re.fullmatch(r"[0-9]{13}", created), "unconfirmed")
    # Allow 30s of venue clock skew, our 30s signing grant and a 7s request.
    require(submitted - 30 <= int(created) // 1000 <= submitted + 67, "unconfirmed")


def _recover(row: dict, order: dict, binance: bool) -> None:
    """Client IDs can be reused. Only bind an unacknowledged placement to a matching receipt."""
    check_creation(row, order.get("created_at"), binance)
    require(order.get("side") in ("BUY", "SELL"), "unconfirmed")
    require(row.get("side") == (order["side"] if binance else order["side"].lower()), "unconfirmed")
    for name, field in (("price", "price" if binance else "px"), ("quantity", "origQty" if binance else "sz")):
        value, expected = row.get(field), order.get(name)
        require(all(isinstance(n, str) and _AMOUNT.fullmatch(n) for n in (value, expected))
                and Decimal(value) == Decimal(expected) > 0, "unconfirmed")
    if not binance:
        require(row.get("tdMode") == order.get("margin_mode"), "unconfirmed")
        if order.get("product") == "swap":
            reduce = order.get("reduce_only")
            require(type(reduce) is bool and row.get("reduceOnly") == str(reduce).lower(), "unconfirmed")


async def send_order(request, binance: bool, action: str, cid: str, product: str, symbol: str,
                     order: dict, venue_order_id: str | None = None, *, demo_post_only=False) -> Snapshot:
    require(action in ("place", "fetch", "cancel"), "unsupported")
    require(action != "cancel" or venue_order_id, "unconfirmed")
    require(not demo_post_only or (not binance and product == "spot"), "unsupported")
    require(isinstance(cid, str) and re.fullmatch(r"[a-zA-Z0-9]{32}", cid), "unsupported")
    if venue_order_id is not None:
        require(isinstance(venue_order_id, str) and re.fullmatch(r"[1-9][0-9]{0,31}", venue_order_id), "unconfirmed")
    inst = _instrument(product, symbol, binance)
    if binance:
        return await _spot(request, action, cid, symbol, order, venue_order_id)

    order_type = "post_only" if demo_post_only else "limit"
    fields = {"instId": inst, "ordId": venue_order_id} if venue_order_id else {"instId": inst, "clOrdId": cid}
    if action == "place":
        fields.update(tdMode=order["margin_mode"], side=order["side"].lower(), ordType=order_type,
                      px=order["price"], sz=order["quantity"])
        if product == "swap":
            fields.update(posSide="net", reduceOnly=order["reduce_only"])
    row = await request(action, fields)
    require(row.get("instId", inst) == inst)
    require(row.get("ordId") == venue_order_id if venue_order_id else row.get("clOrdId") == cid)
    if action != "fetch":
        require(row.get("sCode") == "0")
        return _snapshot("open" if action == "place" else "cancel_pending", row.get("ordId"))
    require(row.get("instId") == inst and row.get("instType") == product.upper() and row.get("ordType") == order_type)
    if product == "swap":
        require(row.get("tdMode") in ("cross", "isolated") and row.get("posSide") == "net")
    else:
        require(row.get("tdMode") == "cash")
    if venue_order_id is None or demo_post_only:
        require(row.get("clOrdId") == cid, "unconfirmed")
        _recover(row, order, False)
    if demo_post_only:
        require(row.get("accFillSz") is not None, "unconfirmed")
    require(isinstance(row.get("state"), str))
    return _snapshot(_OKX_STATES.get(row["state"], "unknown"), row.get("ordId"), row.get("accFillSz"))


async def _spot(request, action: str, cid: str, symbol: str, order: dict, venue_order_id: str | None) -> Snapshot:
    fields = {"symbol": symbol}
    if action == "place":
        fields.update(newClientOrderId=cid, type="LIMIT", timeInForce="GTC", newOrderRespType="RESULT",
                      side=order["side"], price=order["price"], quantity=order["quantity"])
    elif venue_order_id:
        # Binance replaces clientOrderId on cancellation, including through its website.
        fields["orderId"] = venue_order_id
    else:
        fields["origClientOrderId"] = cid
    row = await request(action, fields)
    require(row.get("symbol") == symbol)
    require(str(row.get("orderId")) == venue_order_id if venue_order_id else row.get("clientOrderId") == cid)
    require(row.get("type") == "LIMIT" and row.get("timeInForce") == "GTC")
    if action == "fetch" and venue_order_id is None:
        _recover(row, order, True)
    require(isinstance(row.get("status"), str))
    status = _BINANCE_STATES.get(row["status"], "unknown")
    if action == "cancel" and status not in ("canceled", "filled"):
        status = "cancel_pending"
    return _snapshot(status, row.get("orderId"), row.get("executedQty"))
