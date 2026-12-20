"""Authenticated account notifications. This transport cannot place or cancel orders.

A frame only invalidates a local view. Persisting the existing REST receipts keeps a
single source of order state, fee attribution and durable history across reconnects.
"""
import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from collections import OrderedDict
from types import SimpleNamespace
from uuid import uuid4

import aiohttp
from yarl import URL

from .order_wire import _AMOUNT, _BINANCE_STATES, _OKX_STATES
from .venue_adapter import Adapter, okx_id
from .venue_client_transport import VenueError, require


class _SigningContext:
    """Adapt pybotters 1.11's WS credential lookup without changing global host tables.

    SDK host names select credential slots only. The SDK has no access to the
    handshake URL and only gets the one read (or demo) credential for this task.
    """
    def __init__(self, adapter, apis, ws, uid):
        from pybotters import Client

        require(set(apis) == {adapter.slot}, "configuration")
        host = {"okx": "ws.okx.com", "okx_demo": "wspap.okx.com",
                "binance": "ws-api.binance.com", "binancespot_testnet": "testnet.binance.vision"}[adapter.slot]
        self._response = SimpleNamespace(url=URL("wss://" + host),
                                         _session=SimpleNamespace(_apis=Client._encode_apis(apis)))
        self.ws = ws
        self.uid = uid

    async def send_json(self, data):
        require(data.get("op") == "login")
        await self.ws.send_json(data)

    async def __aiter__(self):
        # The SDK logs provider errors verbatim. Only pass a validated ACK to it.
        msg = await self.ws.receive()
        require(msg.type == aiohttp.WSMsgType.TEXT)
        ack = msg.json()
        require(isinstance(ack, dict) and ack.get("event") == "login" and ack.get("code") == "0", "auth")
        require(self.uid is None or ack.get("uid", self.uid) == self.uid, "auth")
        yield msg


async def _json(ws):
    frame = await ws.receive()
    require(frame.type == aiohttp.WSMsgType.TEXT)
    if frame.data == "pong":
        return None
    data = frame.json()
    require(isinstance(data, dict))
    return data


async def _subscribe(ws, adapter, apis, uid):
    from pybotters.ws import Auth, MessageSign

    context = _SigningContext(adapter, apis, ws, uid)
    if adapter.venue == "binance":
        rid = uuid4().hex
        request = {"id": rid, "method": "userDataStream.subscribe.signature"}
        MessageSign.binance(context, request)
        await ws.send_json(request)
        data = await _json(ws)
        require(data and data.get("id") == rid and data.get("status") == 200, "auth")
        sub = data["result"]["subscriptionId"]
        require(type(sub) is int and sub >= 0)
        return Notifications(sub, uid), ()

    await Auth.okx(context)
    args = [{"channel": "orders", "instType": "SPOT"}]
    if not adapter.demo:
        # This channel pushes actual balance and position changes, not periodic mark updates.
        args.append({"channel": "balance_and_position"})
        if adapter.swaps:
            args.append({"channel": "orders", "instType": "SWAP"})
    await ws.send_json({"op": "subscribe", "args": args})
    pending = list(args)
    parser, early = Notifications(args, uid), []
    while pending:
        msg = await _json(ws)
        require(msg and msg.get("event") not in ("error", "notice", "channel-conn-count-error"))
        if msg.get("event") == "subscribe":
            require(msg.get("arg") in pending and msg.get("code", "0") == "0")
            pending.remove(msg["arg"])
        elif parser.classify(msg) == "orders":
            # An order may race the remaining ACKs and still be absent from REST.
            # Retain only its checkable fields, never the raw message.
            for receipt in observations(adapter, msg):
                require(len(early) < 512, "limit")
                early.append(receipt)
    return parser, tuple(early)


@dataclass(frozen=True)
class Observation:
    product: str
    symbol: str
    order_id: str
    status: str
    filled: Decimal

    @property
    def key(self):
        return f"order:{self.product}:{self.symbol}:{self.order_id}"

    def verified(self, status, filled):
        if filled is None:
            return False
        if self.status == "partial":
            return status in ("partial", "filled", "canceled") and Decimal(filled) >= self.filled
        return status == self.status and Decimal(filled) == self.filled


def observations(adapter, frame):
    """A push may precede REST. Keep only the minimum evidence required for a recheck."""
    binance = adapter.venue == "binance"
    if binance and frame["event"]["e"] != "executionReport":
        return
    for row in ([frame["event"]] if binance else frame["data"]):
        if binance:
            symbol, product = row.get("s"), "spot"
            oid, status = row.get("i"), _BINANCE_STATES.get(row.get("X"))
            quantity = row.get("z")
        else:
            product = frame["arg"]["instType"].lower()
            inst = row.get("instId", "")
            symbol = inst.removesuffix("-SWAP").replace("-", "")
            if inst != okx_id(symbol) + ("-SWAP" if product == "swap" else ""):
                continue
            oid, status = row.get("ordId"), _OKX_STATES.get(row.get("state"))
            quantity = row.get("accFillSz")
        if not adapter.supports(product, symbol) or status not in ("partial", "filled", "canceled", "rejected"):
            continue
        require(re.fullmatch(r"[1-9][0-9]{0,31}", str(oid)))
        require(isinstance(quantity, str) and _AMOUNT.fullmatch(quantity))
        amount = Decimal(quantity)
        require(status not in ("partial", "filled") or amount > 0)
        yield Observation(product, symbol, str(oid), status, amount)


class Notifications:
    def __init__(self, subscription, uid):
        self.subscription, self.uid = subscription, uid
        self.seen = OrderedDict()

    def classify(self, frame):
        if type(self.subscription) is int:
            require(frame.get("subscriptionId") == self.subscription and type(frame["subscriptionId"]) is int)
            event = frame["event"]
            require(isinstance(event, dict))
            name = event["e"]
            require(name not in ("eventStreamTerminated", "listenKeyExpired"))
            kind = {"executionReport": "orders", "listStatus": "orders",
                    "outboundAccountPosition": "account", "balanceUpdate": "account",
                    "externalLockUpdate": "account"}.get(name)
            if kind is None:
                return None
        else:
            if frame.get("event") == "channel-conn-count":
                return None
            require("event" not in frame and frame.get("arg") in self.subscription)
            rows = frame["data"]
            require(isinstance(rows, list) and all(isinstance(r, dict)
                    and (self.uid is None or r.get("uid", self.uid) == self.uid) for r in rows))
            if not rows:
                return None
            kind = "orders" if frame["arg"]["channel"] == "orders" else "account"
        # Equal timestamps can mean different partial fills. Collapse only
        # exact repeats, leave ordering and unique IDs to the durable importer.
        token = hashlib.sha256(json.dumps(frame, sort_keys=True).encode()).digest()
        if token in self.seen:
            return None
        self.seen[token] = None
        if len(self.seen) > 512:
            self.seen.popitem(last=False)
        return kind


async def _read(ws, adapter, apis, uid, notify):
    async with asyncio.timeout(12):
        parser, early = await _subscribe(ws, adapter, apis, uid)
    notify("connected")
    if early:
        notify("orders", early)
    while True:
        if adapter.venue == "okx":
            try:
                frame = await asyncio.wait_for(_json(ws), 18)
            except TimeoutError:
                await ws.send_str("ping")
                frame = await asyncio.wait_for(_json(ws), 8)
            if frame is None:
                continue
        else:
            # aiohttp handles ping/pong independently of account activity.
            frame = await _json(ws)
            require(frame is not None)
        kind = parser.classify(frame)
        if kind:
            if kind == "orders":
                notify(kind, tuple(observations(adapter, frame)))
            else:
                notify(kind)


async def listen(adapter: Adapter, apis, uid, notify):
    # aiohttp ws_connect follows redirects. Block a second handshake even if
    # redirected to the same server, before any API message can be sent.
    sent = False

    async def guard(request, send):
        nonlocal sent
        require(not sent and request.method == "GET" and request.url == URL(adapter.socket))
        sent = True
        return await send(request)

    try:
        async with aiohttp.ClientSession(
            trust_env=False, cookie_jar=aiohttp.DummyCookieJar(), middlewares=(guard,),
            timeout=aiohttp.ClientTimeout(total=10),
        ) as session:
            async with session.ws_connect(adapter.socket, max_msg_size=1_048_576, heartbeat=20) as ws:
                require(sent)
                await _read(ws, adapter, apis, uid, notify)
    except VenueError:
        raise
    except Exception:
        pass
    raise VenueError("unavailable")
