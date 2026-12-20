"""Native spot instructions. Only a fully identified child can become a fill-bearing order."""
import re
from dataclasses import dataclass
from decimal import Decimal

from .order_wire import (
    _AMOUNT, _BINANCE_STATES, _OKX_STATES, _snapshot, check_creation, require, Snapshot,
)
from .venue_adapter import okx_id, valid_spot_symbol
from .venue_native import LIST_ID_PATTERN, list_cid, stop_cid, trigger_type


@dataclass(frozen=True)
class NativeReport:
    orders: tuple[Snapshot, ...] = ()
    group_id: str | None = None
    state: str | None = None
    member: str | None = None


@dataclass(frozen=True)
class LimitReport:
    order: Snapshot
    price: str
    quantity: str


def _id(value):
    require(type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,31}", str(value)), "unconfirmed")
    return str(value)


def _list_id(value):
    require(type(value) in (int, str) and re.fullmatch(LIST_ID_PATTERN, str(value)), "unconfirmed")
    return str(value)


def _number(value):
    require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0, "unconfirmed")
    return value


def _same(observed, target):
    require(Decimal(_number(observed)) == Decimal(target), "unconfirmed")


def _snapshot_of(row, binance):
    status, oid, filled = ("status", "orderId", "executedQty") if binance else ("state", "ordId", "accFillSz")
    states = _BINANCE_STATES if binance else _OKX_STATES
    require(isinstance(row.get(status), str) and row[status] in states and row.get(filled) is not None, "unconfirmed")
    return _snapshot(states[row[status]], row.get(oid), row[filled])


async def read_limit(wire, fields, oid, *, group=None):
    """Read back a specific spot limit after a trigger, amendment or racing cancellation."""
    symbol, side = fields["symbol"], fields["side"]
    oid = _id(oid)
    if wire.binance:
        row = await wire.request("fetch", dict(symbol=symbol, orderId=oid))
        require(row.get("symbol") == symbol and row.get("side") == side and row.get("type") == "LIMIT"
                and row.get("timeInForce") == "GTC" and row.get("orderListId", -1) == -1, "unconfirmed")
        price, qty = row.get("price"), row.get("origQty")
    else:
        inst = okx_id(symbol)
        row = await wire.request("fetch", dict(instId=inst, ordId=oid))
        require(row.get("instId") == inst and row.get("side") == side.lower() and row.get("ordType") == "limit"
                and row.get("tdMode") == "cash" and row.get("instType") == "SPOT", "unconfirmed")
        require(row.get("algoId") in (None, "", group), "unconfirmed")
        price, qty = row.get("px"), row.get("sz")
    reply = _snapshot_of(row, wire.binance)
    require(reply.venue_order_id == oid, "unconfirmed")
    return LimitReport(reply, _number(price), _number(qty))


def _binance_leg(row, fields, cid, oid, group, *, stop=False, recover=False):
    native = fields["native"]
    expected = "STOP_LOSS_LIMIT" if stop else trigger_type(fields)
    require(row.get("symbol") == fields["symbol"] and row.get("side") == fields["side"]
            and row.get("type") == expected and row.get("timeInForce") == "GTC", "unconfirmed")
    if oid is None:
        require(row.get("clientOrderId") == cid, "unconfirmed")
    else:
        require(_id(row.get("orderId")) == oid, "unconfirmed")
    if recover:
        check_creation(row, fields["created_at"], True)
    if group is not None:
        require(_list_id(row.get("orderListId")) == group, "unconfirmed")
    else:
        require(row.get("orderListId", -1) == -1, "unconfirmed")
    _same(row.get("origQty"), fields["quantity"])
    _same(row.get("price"), native["stop_price"] if stop else fields["price"])
    _same(row.get("stopPrice"), native["stop_trigger" if stop else "trigger"])
    return _snapshot_of(row, True)


def _list_ids(row, symbol, cid):
    require(row.get("symbol") == symbol and row.get("contingencyType") == "OCO"
            and row.get("listClientOrderId") == list_cid(cid), "unconfirmed")
    items = row.get("orders")
    require(isinstance(items, list) and len(items) == 2 and all(x.get("symbol") == symbol for x in items), "unconfirmed")
    ids = {x.get("clientOrderId"): _id(x.get("orderId")) for x in items}
    require(set(ids) == {cid, stop_cid(cid)} and len(set(ids.values())) == 2, "unconfirmed")
    return _list_id(row.get("orderListId")), ids[cid], ids[stop_cid(cid)]


def _pair(first, second, group):
    # Two fills would violate the exchange's mutual-exclusion contract.
    # Never project that combination as a successful pair.
    require(not (Decimal(first.filled or "0") and Decimal(second.filled or "0")), "unconfirmed")
    return NativeReport((first, second), group)


async def _binance(wire, action, cid, fields, oid, group, peer):
    symbol, native = fields["symbol"], fields["native"]
    common = dict(symbol=symbol, side=fields["side"], quantity=fields["quantity"], newOrderRespType="RESULT")
    if native["kind"] != "oco":
        if action == "place":
            row = await wire.request("place", dict(common, type=trigger_type(fields), newClientOrderId=cid,
                                                   timeInForce="GTC", price=fields["price"], stopPrice=native["trigger"]))
        elif action == "cancel":
            row = await wire.request("cancel", dict(symbol=symbol, orderId=_id(oid)))
            require(row.get("symbol") == symbol and _id(row.get("orderId")) == oid, "unconfirmed")
            return NativeReport(state="cancel_pending")
        else:
            key = dict(orderId=_id(oid)) if oid else dict(origClientOrderId=cid)
            row = await wire.request("fetch", dict(key, symbol=symbol))
        return NativeReport((_binance_leg(row, fields, cid, oid, None, recover=action == "fetch" and not oid),))

    if action == "place":
        tp, sl = ("above", "below") if fields["side"] == "SELL" else ("below", "above")
        row = await wire.request("place_list", {
            **common, "listClientOrderId": list_cid(cid),
            tp + "Type": "TAKE_PROFIT_LIMIT", tp + "TimeInForce": "GTC", tp + "ClientOrderId": cid,
            tp + "StopPrice": native["trigger"], tp + "Price": fields["price"],
            sl + "Type": "STOP_LOSS_LIMIT", sl + "TimeInForce": "GTC", sl + "ClientOrderId": stop_cid(cid),
            sl + "StopPrice": native["stop_trigger"], sl + "Price": native["stop_price"],
        })
        group, oid, peer = _list_ids(row, symbol, cid)
        reports = row.get("orderReports")
        require(isinstance(reports, list) and len(reports) == 2, "unconfirmed")
        evidence = {_id(r.get("orderId")): r for r in reports}
        require(set(evidence) == {oid, peer}, "unconfirmed")
        return _pair(_binance_leg(evidence[oid], fields, cid, None, group),
                     _binance_leg(evidence[peer], fields, stop_cid(cid), None, group, stop=True), group)
    if action == "cancel":
        group = _list_id(group)
        row = await wire.request("cancel_list", dict(symbol=symbol, orderListId=group))
        require(_list_id(row.get("orderListId")) == group and row.get("symbol") == symbol, "unconfirmed")
        return NativeReport(group_id=group, state="cancel_pending")
    recover = group is None
    if recover:
        row = await wire.request("fetch_list", {"origClientOrderId": list_cid(cid)})
        group, oid, peer = _list_ids(row, symbol, cid)
    else:
        group = _list_id(group)
    # Reading both legs also works after cancellation changes the client IDs.
    tp = await wire.request("fetch", dict(symbol=symbol, orderId=_id(oid)))
    sl = await wire.request("fetch", dict(symbol=symbol, orderId=_id(peer)))
    return _pair(_binance_leg(tp, fields, cid, oid, group, recover=recover),
                 _binance_leg(sl, fields, stop_cid(cid), peer, group, stop=True, recover=recover), group)


def _algo(cid, fields):
    native = fields["native"]
    kind = native["kind"]
    order = dict(instId=okx_id(fields["symbol"]), side=fields["side"].lower(), tdMode="cash", sz=fields["quantity"],
                 algoClOrdId=cid, ordType=kind if kind in ("trigger", "oco") else "conditional")
    if kind == "trigger":
        order.update(triggerPx=native["trigger"], orderPx=fields["price"], triggerPxType="last")
    if kind in ("take_profit", "oco"):
        order.update(tpTriggerPx=native["trigger"], tpOrdPx=fields["price"], tpTriggerPxType="last")
    if kind in ("stop_loss", "oco"):
        order.update(slTriggerPx=native.get("stop_trigger", native["trigger"]),
                     slOrdPx=native.get("stop_price", fields["price"]), slTriggerPxType="last")
    return order


def _verify_algo(row, expected, group, fields):
    require(row.get("instType") == "SPOT", "unconfirmed")
    for name, value in expected.items():
        if name.endswith("Px") or name == "sz":
            _same(row.get("ordPx" if name == "orderPx" else name), value)
        else:
            require(row.get(name) == value, "unconfirmed")
    for key in ("slTriggerPx", "tpTriggerPx", "triggerPx"):
        require(key in expected or not row.get(key), "unconfirmed")
    if not group:
        check_creation(row, fields["created_at"], False)
    algo = _id(row.get("algoId"))
    require(not group or group == algo, "unconfirmed")
    return algo


async def _okx(wire, action, cid, fields, oid, group, member):
    order = _algo(cid, fields)
    if action == "place":
        row = await wire.request("place_algo", order)
        require(row.get("sCode") == "0" and row.get("algoClOrdId") == cid, "unconfirmed")
        return NativeReport(group_id=_id(row.get("algoId")), state="open")
    if action == "cancel":
        if oid:
            row = await wire.request("cancel", dict(instId=order["instId"], ordId=_id(oid)))
            require(_id(row.get("ordId")) == oid, "unconfirmed")
        else:
            row = await wire.request("cancel_algo", [dict(instId=order["instId"], algoId=_id(group))])
            require(_id(row.get("algoId")) == group, "unconfirmed")
        require(row.get("sCode") == "0", "unconfirmed")
        return NativeReport(group_id=group, state="cancel_pending")
    if not oid:
        row = await wire.request("fetch_algo", dict(algoId=_id(group)) if group else dict(algoClOrdId=cid))
        group = _verify_algo(row, order, group, fields)
        children = row.get("ordIdList")
        require(isinstance(children, list) and not row.get("subAlgoIdList"), "unconfirmed")
        if row.get("state") in ("live", "canceled", "order_failed"):
            require(not children and not row.get("ordId"), "unconfirmed")
            state = {"live": "open", "canceled": "canceled", "order_failed": "rejected"}[row["state"]]
            return NativeReport(group_id=group, state=state)
        require(row.get("state") == "effective" and len(children) == 1, "unconfirmed")
        oid = _id(children[0])
        require(row.get("ordId") in (None, "", oid), "unconfirmed")
        if order["ordType"] == "oco":
            require(row.get("actualSide") in ("tp", "sl"), "unconfirmed")
            member = "stop_loss" if row["actualSide"] == "sl" else "take_profit"
    # A triggered instruction is not proof of a fill. Follow exactly the
    # spawned limit, including after it outlives the algo history window.
    report = await read_limit(wire, fields, oid, group=group)
    native = fields["native"]
    _same(report.price, native["stop_price"] if member == "stop_loss" else fields["price"])
    _same(report.quantity, fields["quantity"])
    return NativeReport((report.order,), group, member=member)


async def native_order(wire, action, cid, fields, *, oid=None, group=None, peer=None, member=None):
    require(action in ("place", "fetch", "cancel") and re.fullmatch(r"[a-f0-9]{32}", cid), "unsupported")
    require(fields["product"] == "spot" and valid_spot_symbol(fields["symbol"]), "unsupported")
    if wire.binance:
        return await _binance(wire, action, cid, fields, oid, group, peer)
    return await _okx(wire, action, cid, fields, oid, group, member)


async def amend_limit(wire, cid, oid, request_id, fields, previous):
    """One native amendment followed by a read, never a cancel and replacement."""
    symbol = fields["symbol"]
    require(fields["product"] == "spot" and valid_spot_symbol(symbol) and not fields.get("native"), "unsupported")
    require(re.fullmatch(r"[a-f0-9]{32}", cid) and re.fullmatch(r"[a-f0-9]{32}", request_id), "unsupported")
    oid = _id(oid)
    qty, price = _number(fields["quantity"]), _number(fields["price"])
    require(Decimal(qty) <= Decimal(previous["quantity"]), "unsupported")
    if wire.binance:
        _same(price, previous["price"])
        require(Decimal(qty) < Decimal(previous["quantity"]), "unsupported")
        row = await wire.request("amend", dict(symbol=symbol, orderId=oid, newQty=qty, newClientOrderId=cid))
        order = row.get("amendedOrder")
        require(isinstance(order, dict) and order.get("symbol") == symbol and _id(order.get("orderId")) == oid
                and order.get("clientOrderId") == cid and order.get("origClientOrderId") == cid, "unconfirmed")
        _same(order.get("qty"), qty)
    else:
        patch = dict(instId=okx_id(symbol), ordId=oid, reqId=request_id, cxlOnFail=False)
        if Decimal(qty) != Decimal(previous["quantity"]):
            patch["newSz"] = qty
        if Decimal(price) != Decimal(previous["price"]):
            patch["newPx"] = price
        require("newPx" in patch or "newSz" in patch, "unsupported")
        row = await wire.request("amend", patch)
        require(_id(row.get("ordId")) == oid and row.get("sCode") == "0"
                and row.get("reqId") == request_id, "unconfirmed")
    # A command acknowledgement, especially an OKX sCode, is not the
    # effective size. Never release a pending amendment on that evidence.
    return await read_limit(wire, fields, oid)
