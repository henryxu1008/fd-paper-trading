"""Regional routing, market admission and binding isolation. No exchange sockets."""
import asyncio
import json
import time
from uuid import uuid4

import pytest

from fd_paper_trading.paper_exchange import venue_accounts
from fd_paper_trading.paper_exchange.venue_adapter import Adapter, Site
from fd_paper_trading.paper_exchange.venue_client import VenueClient, VenueError
from fd_paper_trading.paper_exchange.venue_config import Account
from fd_paper_trading.paper_exchange.venue_markets import accepts, read_markets, spot_rules, swap_rules
from fd_paper_trading.paper_exchange.order_wire import ProtocolError
from test_exchange_connections import call, configure as credentials, intent
from test_exchange_rehearsal import FUNDS, PERM, ROOT, SPEC, START, desk, market, ok as replies
from test_exchange_sandbox import wire
from test_exchange_venue_accounts import configure, entry
from test_exchange_venue_client import OKX, SPOT, ok, okx_read, wire as transport
from test_paper_exchange import venue


@pytest.mark.parametrize("values", [
    {"site": "www.okx.com"}, {"site": "GLOBAL"}, {"venue": "binance", "site": "eea"},
    {"site": "us", "allow_swap": True}, {"private_stream": "true"}, {"spot_symbols": []},
    {"spot_symbols": ["BTCUSDT"] * 2}, {"spot_symbols": ["BTC-USD"]}, {"spot_symbols": ["USDTUSDT"]},
    {"spot_symbols": ["btcusdt"]}, {"spot_symbols": ["BTCUSDT"] + [f"XX{i}USDT" for i in range(6)]},
])
def test_server_watchlist_and_site_reject_unsafe_values(configure, values):
    owner = uuid4()
    configure(entry(owner, **values))
    with pytest.raises(VenueError, match="configuration"):
        venue_accounts.accounts(owner)


@pytest.mark.parametrize("site,host", [("global", "openapi"), ("us", "us"), ("eea", "eea")])
async def test_live_spot_markets_stay_on_account_site_and_do_not_inherit_demo(transport, configure, monkeypatch, site, host):
    calls, handlers = transport
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "eea" if site != "eea" else "us")
    owner = uuid4()
    original = Account(**entry(owner))
    account = Account(**entry(owner, site=site, spot_symbols=["SOLUSDT"]))
    assert (account.binding == original.binding) == (site == "global")
    assert account.key_id() != original.key_id()
    okx_read(handlers)
    handlers["GET", "/api/v5/account/config"] = ok({**OKX, "acctLv": "1"})
    client = account.client()
    assert await client.identity() == "4242"
    data = await client.read(0)
    venue_accounts._validate(data)
    assert [i["symbol"] for i in data["instruments"]] == ["SOLUSDT"]
    assert {e["symbol"] for e in data["events"]} == {"SOLUSDT"}
    assert all(r.url.host == host + ".okx.com" and "x-simulated-trading" not in r.headers for r in calls)
    assert calls[0].headers["OK-ACCESS-KEY"] == "dummy-FD_FIXTURE_READER_KEY"
    assert "OK-ACCESS-KEY" not in next(c for c in calls if "/public/" in c.url.path).headers
    handlers["GET", "/api/v5/public/instruments"] = ok(dict(SPEC, instId="SOL-USDT", baseCcy="SOL", state="suspend"))
    await client.identity()
    assert not (await client.read(0))["instruments"]
    handlers["GET", "/api/v5/public/instruments"] = ok(SPEC)
    await client.identity()
    with pytest.raises(VenueError):
        await client.read(0)


async def test_read_and_execution_transports_cannot_be_repointed_to_demo(transport):
    calls, handlers = transport
    with pytest.raises(VenueError, match="configuration"):
        VenueClient("okx", "key", "secret", "passphrase", adapter=Adapter("okx", Site.US, True))
    assert not calls
    adapter = Adapter("okx", Site.US, False, ("SOLUSDT",))
    client = VenueClient("okx", "key", "secret", "passphrase", adapter=adapter)
    handlers["GET", "/api/v5/account/config"] = ok(dict(OKX, perm="read_only,trade"))
    await client.identity(write=True)
    with pytest.raises(VenueError, match="unsupported"):
        await client.preflight(SPOT)
    await client.preflight(dict(SPOT, symbol="SOLUSDT"))
    cid = uuid4().hex
    handlers["POST", "/api/v5/trade/order"] = ok(dict(ordId="3", sCode="0", clOrdId=cid))
    await client.place(cid, dict(SPOT, symbol="SOLUSDT"))
    assert calls[-1].url.host == "us.okx.com" and json.loads(calls[-1].body.decode())["instId"] == "SOL-USDT"
    assert "x-simulated-trading" not in calls[-1].headers


async def test_demo_watchlist_binds_preflight_and_final_receipt_to_selected_pair(desk, monkeypatch, configure):
    v = desk
    credentials(monkeypatch, str(v.uid), "OKX")
    monkeypatch.setenv("FD_SANDBOX_OKX_SYMBOLS", "ETHUSDT,SOLUSDT")
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "us")
    options = next(c for c in (await call(v))["connections"] if c["venue"] == "okx")
    assert options["adapter"]["spot_symbols"] == ["ETHUSDT", "SOLUSDT"]
    assert (await call(v, ROOT + "/preview", {"symbol": "BTCUSDT"}))["stage"] == "spec"
    assert not v.calls
    clock, spec, ticker = market()
    spec = dict(spec, instId="SOL-USDT", baseCcy="SOL")
    v.replies.extend(replies(clock, spec, dict(ticker, instId="SOL-USDT"), PERM, FUNDS))
    review = await call(v, ROOT + "/preview", {"symbol": "SOLUSDT"})
    assert review["market"]["symbol"] == "SOLUSDT"
    row = dict(v.ack, cTime=str(int(time.time() * 1000)), instId="SOL-USDT", instType="SPOT",
               tdMode="cash", ordType="post_only", side="buy", px=review["market"]["price"],
               sz=review["market"]["quantity"], state="live", accFillSz="0")
    v.replies.extend(replies(v.ack, row, v.ack, dict(row, state="canceled")))
    path = ROOT + "/" + review["review_id"] + "/run"
    result = await call(v, path, START)
    assert result["result"] == "passed" and result["symbol"] == "SOLUSDT"
    assert all(c.url.host == "us.okx.com" for c in v.calls)
    configure(entry(v.uid), entry(v.uid, site="us", uid="456", id="regional", read_env="FD_FIXTURE_OTHER"))
    report = (await v.client.get("/api/v1/exchange/venues", headers=v.auth)).json()
    assert [a["rehearsed"] for a in report["accounts"]] == [False, True]


async def test_simulation_never_places_a_disabled_or_off_grid_order(desk, monkeypatch):
    v = desk
    credentials(monkeypatch, str(v.uid), "OKX")
    monkeypatch.setenv("FD_SANDBOX_OKX_SYMBOLS", "SOLUSDT")
    await call(v, "/okx/orders", intent(), status=409)
    assert not v.calls
    spec = dict(SPEC, instId="SOL-USDT", baseCcy="SOL")
    v.replies.extend(replies(dict(spec, state="suspend"), spec))
    for price in ("100", "100.01"):
        v.cid = uuid4()
        result = await call(v, "/okx/orders", intent(symbol="SOLUSDT", price=price))
        assert result["status"] == "rejected"
    assert len(v.calls) == 2 and all(c.method == "GET" and "OK-ACCESS-KEY" not in c.headers for c in v.calls)


async def test_failed_market_cancels_sibling_requests_before_returning():
    started, stopped = asyncio.Event(), asyncio.Event()

    async def slow():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def fail():
        await started.wait()
        raise ProtocolError("spec")

    with pytest.raises(ProtocolError, match="spec"):
        await asyncio.wait_for(read_markets(fail(), slow()), 2)
    assert stopped.is_set()


def test_suspended_swap_keeps_contract_value_but_provides_no_order_terms():
    item = dict(instId="BTC-USDT-SWAP", instType="SWAP", ctType="linear", settleCcy="USDT",
                ctValCcy="BTC", ctVal="0.01", ctMult="1", state="suspend")
    assert swap_rules(item, "BTCUSDT") == ("0.01", None)
    with pytest.raises(ProtocolError):
        swap_rules(dict(item, ctMult="2"), "BTCUSDT")


def test_symbol_rules_require_consistent_terms_and_exact_decimal_steps():
    item = dict(symbol="SOLUSDT", baseAsset="SOL", quoteAsset="USDT", status="TRADING", orderTypes=["LIMIT"],
                isSpotTradingAllowed=True, filters=[
                    dict(filterType="PRICE_FILTER", tickSize="0.01"),
                    dict(filterType="LOT_SIZE", stepSize="0.001", minQty="0.001"),
                    dict(filterType="MIN_NOTIONAL", minNotional="5")])
    rules = spot_rules(item, "SOLUSDT", True)
    assert accepts(rules, "0.05", "100") and not accepts(rules, "0.049", "100")
    assert not accepts(rules, "0.0999", "100") and not accepts(rules, "1", "99.001")
    assert spot_rules(dict(item, status="BREAK"), "SOLUSDT", True) is None
    with pytest.raises(ProtocolError):
        spot_rules(dict(item, filters=item["filters"] * 2), "SOLUSDT", True)
