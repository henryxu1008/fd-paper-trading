"""Exercise SDK-signed handshakes and private notifications without opening any socket."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from yarl import URL

from fd_paper_trading.paper_exchange import venue_socket as socket
from fd_paper_trading.paper_exchange.venue_adapter import Adapter, Site
from fd_paper_trading.paper_exchange.venue_client import VenueClient, VenueError


class Socket:
    def __init__(self, messages):
        self.messages, self.sent = list(messages), []

    async def receive(self):
        if not self.messages:
            return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)
        data = self.messages.pop(0)
        if callable(data):
            data = data(self.sent[-1])
        return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(data), None)

    async def send_json(self, data):
        self.sent.append(data)


@pytest.mark.parametrize("site,live,demo", [
    (Site.GLOBAL, "ws", "wspap"), (Site.US, "wsus", "wsuspap"), (Site.EEA, "wseea", "wseeapap"),
])
@pytest.mark.parametrize("sim", [True, False])
async def test_okx_signed_login_ack_and_duplicate_order_frames(site, live, demo, sim):
    adapter = Adapter("okx", site, sim)
    assert adapter.socket == f"wss://{demo if sim else live}.okx.com/ws/v5/private"
    orders = dict(channel="orders", instType="SPOT")
    balance = dict(channel="balance_and_position")
    args = [orders]
    if not sim:
        args.append(balance)
    if adapter.swaps:
        args.append(dict(channel="orders", instType="SWAP"))
    update = dict(arg=orders, data=[dict(instId="BTC-USDT", ordId="1", state="live", uTime="124")])
    messages = [dict(event="login", code="0", uid="4242"), dict(event="channel-conn-count"),
                *[dict(event="subscribe", arg=arg) for arg in reversed(args)], update, update,
                dict(arg=orders, data=[dict(instId="BTC-USDT", ordId="1", state="filled", accFillSz="1", uTime="124")])]
    if not sim:
        messages.append(dict(arg=balance, data=[dict(uid="4242", eventType="filled")]))
    ws = Socket(messages)
    events = []
    with pytest.raises(VenueError):  # final close
        await socket._read(ws, adapter, {adapter.slot: ["dummy", "test-secret", "pass"]}, "4242",
                           lambda *args: events.append(args))
    assert events[2][1][0].key == "order:spot:BTCUSDT:1"
    events = [e[0] for e in events]
    login, subscription = ws.sent
    assert login["op"] == "login" and login["args"][0]["apiKey"] == "dummy"
    assert login["args"][0]["sign"] and "test-secret" not in json.dumps(ws.sent)
    assert subscription == {"op": "subscribe", "args": args}
    assert events == ["connected", "orders", "orders"] + ([] if sim else ["account"])


async def test_order_before_final_subscription_ack_still_requires_a_rest_match():
    adapter = Adapter("okx", Site.US, False)
    orders = dict(channel="orders", instType="SPOT")
    update = dict(arg=orders, data=[dict(instId="ETH-USDT", ordId="129", state="filled", accFillSz="1")])
    ws = Socket([dict(event="login", code="0"), dict(event="subscribe", arg=orders), update,
                 dict(event="subscribe", arg=dict(channel="balance_and_position")), update])
    events = []
    with pytest.raises(VenueError):  # final close
        await socket._read(ws, adapter, {"okx": ["key", "secret", "pass"]}, "42", lambda *a: events.append(a))
    assert not ws.messages
    assert [e[0] for e in events] == ["connected", "orders"]
    assert events[1][1][0].key == "order:spot:ETHUSDT:129"


@pytest.mark.parametrize("sim", [True, False])
async def test_binance_signed_subscription_filters_id_and_terminates_on_drop(sim):
    adapter = Adapter("binance", Site.GLOBAL, sim)
    assert adapter.socket == ("wss://ws-api.testnet.binance.vision/ws-api/v3" if sim
                              else "wss://ws-api.binance.com/ws-api/v3")
    def ack(req):
        return {"id": req["id"], "status": 200, "result": {"subscriptionId": 0}}

    update = {"subscriptionId": 0, "event": {"e": "executionReport", "i": 3, "X": "FILLED", "s": "ETHUSDT", "z": "1"}}
    ws = Socket([ack, update, update, {"subscriptionId": 0, "event": {"e": "balanceUpdate"}},
                 dict(update, subscriptionId=1)])
    events = []
    with pytest.raises(VenueError):
        await socket._read(ws, adapter, {adapter.slot: ["test-key", "test-secret"]}, None,
                           lambda *args: events.append(args))
    assert events[1][1][0].key == "order:spot:ETHUSDT:3"
    events = [e[0] for e in events]
    [request] = ws.sent
    assert request["method"] == "userDataStream.subscribe.signature"
    assert request["params"]["apiKey"] == "test-key" and len(request["params"]["signature"]) == 64
    assert "test-secret" not in json.dumps(request)
    assert events == ["connected", "orders", "account"]
    assert not ws.messages


@pytest.mark.parametrize("bad", [
    {"event": "error", "msg": "sensitive-provider-message"},
    {"event": "login", "code": "1"}, {"event": "login", "uid": "999", "code": "0"},
])
async def test_login_failure_never_logs_payload_or_marks_connected(bad, caplog):
    adapter = Adapter("okx", Site.US, False)
    ws = Socket([bad])
    events = []
    with pytest.raises(VenueError) as e:
        await socket._read(ws, adapter, {"okx": ["key", "secret", "pass"]}, "42", events.append)
    assert not events and len(ws.sent) == 1
    assert "sensitive-provider-message" not in caplog.text + str(e.value)


async def test_redirect_guard_blocks_second_handshake_before_login(monkeypatch):
    adapter = Adapter("okx", Site.EEA, True)
    sent = AsyncMock()
    async def handshake(session, url, **options):
        assert not session.trust_env and url == adapter.socket
        guard, = session._middlewares
        await guard(SimpleNamespace(method="GET", url=URL(url)), sent)
        await guard(SimpleNamespace(method="GET", url=URL("wss://bad.invalid/")), sent)

    monkeypatch.setattr(aiohttp.ClientSession, "_ws_connect", handshake)
    with pytest.raises(VenueError):
        await socket.listen(adapter, {"okx_demo": ["key", "secret", "pass"]}, None, pytest.fail)
    sent.assert_awaited_once()


async def test_live_socket_requires_a_fresh_single_use_reader_capability(monkeypatch):
    client = VenueClient("okx", "key", "secret", "pass")
    listen = AsyncMock()
    monkeypatch.setattr(socket, "listen", listen)
    permissions = AsyncMock(return_value=[dict(uid="42", perm="read_only,trade")])
    monkeypatch.setattr(client._wire, "request", permissions)
    await client.identity(write=True)
    with pytest.raises(VenueError):
        await client.listen(pytest.fail)
    listen.assert_not_awaited()
    permissions.return_value = [dict(uid="42", perm="read_only")]
    await client.identity()
    await client.listen(pytest.fail)
    with pytest.raises(VenueError):
        await client.listen(pytest.fail)
    listen.assert_awaited_once()
    assert listen.await_args.args[2] == "42"


def test_notifications_are_bounded_never_merge_accounts_and_reject_termination():
    channel = {"channel": "balance_and_position"}
    parser = socket.Notifications([channel], "123")
    for i in range(600):
        assert parser.classify(dict(arg=channel, data=[dict(uid="123", pTime=i)])) == "account"
    assert len(parser.seen) == 512
    with pytest.raises(VenueError):
        parser.classify(dict(arg=channel, data=[dict(uid="999")]))
    with pytest.raises(VenueError):
        socket.Notifications(0, None).classify({"subscriptionId": 0, "event": {"e": "eventStreamTerminated"}})
