"""Offline wire contracts for the internal, account-free reader."""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from fd_paper_trading.api.app import create_app
from fd_paper_trading.api.routes import exchange_admin
from fd_paper_trading.paper_exchange import acceptance, incidents, site_capacity
from fd_paper_trading.paper_exchange import quote_reader as reader
from fd_paper_trading.paper_exchange import trial_quotes as quotes
from fd_paper_trading.paper_exchange.catalogue import PAIRS
from fd_paper_trading.paper_exchange.public_data import CRYPTO, REST, SPOT_STREAMS, WSS
from fd_paper_trading.paper_exchange.runtime import Runtime
from fd_paper_trading.paper_exchange.trial_tape import TrialTape
from fd_paper_trading.venue_runtime import read_runtime

NOW = 1_700_000_000
STAMP = NOW * 1000


def fx(ts=STAMP, value="1.0645"):
    return dict(market="EUR/USD", mark=value, index="1.0644", updatedAt=ts)


def xyz(ts=STAMP, ask="3524.03"):
    return dict(coin="xyz:GOLD", time=ts,
                levels=[[dict(px="3524.01", sz="2")], [dict(px=ask, sz="3")]])


def test_explicit_live_mode_never_enables_private_venue_or_replicas(monkeypatch):
    monkeypatch.delenv("FD_TRIAL_ENABLED", raising=False)
    for enabled in ("true", "1", "", "01"):
        monkeypatch.setenv("FD_TRIAL_LIVE_QUOTES", enabled)
        with pytest.raises(ValueError, match="FD_TRIAL_LIVE_QUOTES"):
            create_app(paper_exchange=True, paper_only=True)
    monkeypatch.setenv("FD_TRIAL_ENABLED", "1")
    monkeypatch.setenv("FD_TRIAL_LIVE_QUOTES", "1")
    with pytest.raises(SystemExit):
        read_runtime(["--exchange", "--replica-port", "4080"])
    with pytest.raises(ValueError, match="isolated"):
        create_app(paper_exchange=True, paper_only=True, public_quotes=True)
    monkeypatch.setenv("FD_SANDBOX_OKX_STREAM", "1")
    with pytest.raises(ValueError, match="isolated"):
        create_app(paper_exchange=True, paper_only=True)
    monkeypatch.delenv("FD_SANDBOX_OKX_STREAM")
    state = SimpleNamespace(public_quotes=False, trial=True, telemetry=None,
                            exchange_tape=TrialTape(data=quotes.TrialPublicData()))
    runtime = Runtime(SimpleNamespace(state=state))
    assert {"publish", "retention", "privacy_retention"} <= runtime.cycles.keys()
    assert not {"venue", "references", "comparisons", "private_streams", "credentials"} & runtime.cycles.keys()
    assert runtime.streams is None


async def test_trial_uses_ledger_identity_for_release_and_capacity_but_observes_each_feed(monkeypatch, tmp_path):
    evidence = tmp_path / "evidence.json"
    for name, value in dict(
        TRIAL_ENABLED="1", TRIAL_LIVE_QUOTES="1", TRIAL_SMTP_MODE="local", TRIAL_SMTP_HOST="127.0.0.1",
        TRIAL_SMTP_PORT="1025", TRIAL_FROM="noreply@example.com", EXCHANGE_TARGET="paper",
        EXCHANGE_RELEASE="a" * 40, EXCHANGE_WORKSPACE_ID=str(uuid4()), EXCHANGE_PEAK_SECONDS="60",
        VENUE_EVIDENCE_FILE=str(evidence),
    ).items():
        monkeypatch.setenv("FD_" + name, value)
    deployment = dict(acceptance.identity(), source="local_synthetic")
    proof = dict(deployment, version=acceptance.VERSION, scope="target", checks={})
    evidence.write_text(json.dumps({"acceptance": proof}), encoding="utf8")
    app = create_app(paper_only=True, paper_exchange=True,
                     database_url="postgresql+asyncpg://127.0.0.1:5432/paper_trading_local")
    state = app.state

    async def overview(_db, state):
        return {"source": state.exchange_tape.name}

    monkeypatch.setattr(exchange_admin, "overview", overview)
    try:
        assert state.db.exchange_source == "local_synthetic"
        assert state.order_window.deployment == site_capacity.binding(deployment)
        request = SimpleNamespace(app=app)
        page = await exchange_admin.monitor(None, None, request)
        assert page["source"] == "trial_quotes"
        assert page["acceptance"]["scope"] == "matched" and not page["acceptance"]["complete"]
        for mismatched in ({"source": "trial_quotes"}, {"source": "public"}, {"release": "b" * 40}):
            evidence.write_text(json.dumps({"acceptance": proof | mismatched}), encoding="utf8")
            page = await exchange_admin.monitor(None, None, request)
            assert page["acceptance"]["scope"] == "mismatch"
        runtime = state.exchange_runtime
        runtime.started = state.exchange_clock() - 60
        monkeypatch.setattr(runtime, "scheduler", SimpleNamespace(running=True))
        report = runtime.snapshot()
        code = "feed_binance_spot"
        assert code in report["alerts"] and incidents._observable(report, code)
        assert exchange_admin.Incident(code=code, operation="acknowledge", revision=0,
                                       request_id=uuid4(), password="sample", reason="Feed offline").code == code
        assert 'paper_alert_active{reason="feed_binance_spot"} 1.0' in state.telemetry.export(report).decode()
        report["feeds"]["binance_spot"]["expected"] = 0
        assert not incidents._observable(report, code)
    finally:
        await state.order_reads.close()
        await state.exchange_feed.close()
        await state.exchange_lab.close()
        state.telemetry.provider.shutdown()
        await state.db.engine.dispose()


def test_trial_uses_exhaustive_fixed_mappings_and_preserves_upstream_time():
    data = quotes.TrialPublicData()
    assert set(CRYPTO) | set(quotes.FX) | set(quotes.XYZ) == set(PAIRS) - {"XGUSD"}
    assert (len(CRYPTO), len(quotes.XYZ), len(quotes.FX)) == (10, 12, 4)
    assert quotes.XYZ["WTIUSD"] == "xyz:CL" and quotes.XYZ["BCOUSD"] == "xyz:BRENTOIL"
    assert quotes.FX["USDJPY"] == "USD/JPY"
    data._receive("fx", [fx(), fx(STAMP - 1, "1.0646")], NOW + 2)
    data._receive("xyz", [xyz()], NOW + 3)
    tape = TrialTape(data=data)
    observed = dict(tape._observations(NOW + 3))
    eur, gold = observed["EURUSD"], observed["XAUUSD"]
    assert eur["price"] == "1.0645" and eur["observed_at"] == NOW and eur["received_at"] == NOW + 2
    assert eur["simulated_depth"] and eur["book"]["bids"]
    assert gold["price"] == "3524.02" and not gold["simulated_depth"]
    assert gold["book"]["asks"][0]["price"] == "3524.03"
    assert gold["reference"] == "xyz:GOLD" and gold["source"] == "hyperliquid_xyz"
    data._lost("fx")
    assert not tape._connected("EURUSD", eur)
    assert tape._connected("XAUUSD", gold)
    assert set(dict(data.observations(NOW + 4))) == {"XAUUSD"}
    data._receive("xyz", [xyz(STAMP + 4000, "3524.00")], NOW + 4)
    data._receive("fx", [fx(STAMP + 8000)], NOW + 4)
    assert data.anomalies == {"XAUUSD", "EURUSD"} and not list(data.observations(NOW + 4))


async def test_trial_clock_reconnect_and_no_external_archive(monkeypatch):
    data = quotes.TrialPublicData()
    requests = []

    async def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/time":
            return httpx.Response(200, json={"serverTime": round(time.time() * 1000)})
        if request.url.path.startswith("/bars/"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, text="broken upstream row\n")

    async def stop(_):
        raise asyncio.CancelledError

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as data.client:
        with monkeypatch.context() as context:
            context.setattr(asyncio, "sleep", stop)
            with pytest.raises(asyncio.CancelledError):
                await data._listen("spot")
        await asyncio.gather(*data.loading.values())
        assert data.connection == 1
        with pytest.raises(ValueError):
            await data.klines("BTCUSDT", "1m", 100, bounds=(0, 6000))
        with pytest.raises(ValueError):
            await data.refresh_comparisons()
    assert requests[0] == quotes.READER + "/time"
    assert sorted(requests[1:]) == sorted([quotes.READER + "/live/spot"] +
                                          [f"{quotes.READER}/bars/{s}/1m" for s in CRYPTO])


async def test_empty_chart_retries_promptly_and_concurrent_clients_share_one_seed():
    data = quotes.TrialPublicData()
    pair = PAIRS["BTCUSDT"]
    key = pair.symbol, "1m"
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=[[(NOW - NOW % 60) * 1000, "10", "12", "9", "11", "34"]])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as data.client:
        for _ in range(20):
            assert not data.candles(pair, "1m", 300)
        await data.loading[key]
        assert not data.candles(pair, "1m", 300) and not data.loading
        data.bars[key] = time.monotonic() - 3, []
        data.candles(pair, "1m", 300)
        await data.loading[key]
        data.bars[key] = time.monotonic() - 3, data.bars[key][1]
        assert data.candles(pair, "1m", 300)[0]["close"] == "11"
        assert not data.loading and calls == ["/bars/BTCUSDT/1m"] * 2


def test_reference_bars_omit_missing_volume_and_reject_wrong_market_or_time():
    t = NOW - NOW % 60
    row = dict(time=t * 1000 + 428, open="1", high="2", low="1", close="1.5")
    assert quotes._bars("EURUSD", "1m", {"data": [row]}, NOW) == [
        dict(time=t, open="1", high="2", low="1", close="1.5", volume=None)]
    xyz_bar = dict(t=t * 1000, s="xyz:AAPL", i="1m", o="321", h="322", l="320", c="321", v="2")
    assert quotes._bars("AAPLUSD", "1m", [xyz_bar], NOW)[0]["volume"] == 2
    for rows in ([dict(xyz_bar, s="xyz:TSLA")], [dict(xyz_bar, i="1d")],
                 [dict(xyz_bar, t=(t + 60) * 1000)], [xyz_bar, xyz_bar]):
        with pytest.raises(ValueError):
            quotes._bars("AAPLUSD", "1m", rows, NOW)


def test_reader_only_exposes_known_market_data_and_never_forwards_caller_input():
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=[])

    with TestClient(reader.app) as client:
        upstream = reader.app.state.client
        reader.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            for path in ("/exchange", "/info", "/live/account", "/live/spot?symbol=OTHER",
                         "/bars/XGUSD/1m", "/bars/BTCUSDT/2d", "/openapi.json"):
                assert client.get(path).status_code == 404
            assert client.post("/bars/AAPLUSD/1m").status_code == 405
            assert not calls
            for path in ("/time", "/bars/BTCUSDT/1m", "/bars/EURUSD/5m", "/bars/AAPLUSD/1h"):
                result = client.get(path + "?url=ignored", headers={"Authorization": "ignored", "Cookie": "x=ignored"})
                assert result.status_code == 200
            assert client.get("/bars/MSFTUSD/1h").status_code == 429
            assert len(calls) == 4 and str(calls[0].url) == REST + "/time"
            assert calls[1].url.params["symbol"] == "BTCUSDT" and calls[1].url.params["limit"] == "300"
            assert str(calls[2].url).startswith(reader.GAINS + "/markets/EUR%2FUSD/candles?")
            assert str(calls[3].url) == reader.INFO
            body = json.loads(calls[3].content)
            assert body["type"] == "candleSnapshot" and body["req"]["coin"] == "xyz:AAPL"
            for request in calls:
                assert "authorization" not in request.headers and "cookie" not in request.headers
                assert "ignored" not in str(request.url)
        finally:
            client.portal.call(reader.app.state.client.aclose)
            reader.app.state.client = upstream


async def test_reader_handles_rate_limits_without_fallback():
    async with reader.lifespan(reader.app):
        reader._pause("spot", httpx.Response(429, headers={"Retry-After": "100"}))
        assert reader._blocked("spot") and not reader._blocked("fx")
        with pytest.raises(reader.HTTPException, match="503"):
            await reader.clock()


async def test_stream_contracts_heartbeat_and_sequence_gap(monkeypatch):
    urls, outgoing = [], []
    items = iter([
        {"op": "ping"},
        {"channel": "prices", "snapshot": True, "seq": 1, "data": [fx(), {"market": "OTHER"}]},
        {"channel": "prices", "snapshot": False, "seq": 3, "data": [fx(STAMP + 1)]},
        {"stream": "btcusdt@ticker", "data": {"e": "serverShutdown"}},
    ])

    async def recv():
        return json.dumps(next(items))

    async def send(body):
        outgoing.append(json.loads(body))

    @asynccontextmanager
    async def fake(url, **kwargs):
        urls.append(url)
        assert kwargs["proxy"] is None
        yield SimpleNamespace(recv=recv, send=send)

    monkeypatch.setattr(reader, "connect", fake)
    assert [x async for x in reader._websocket("fx")] == [[fx()]]
    assert [x async for x in reader._websocket("spot")] == []
    assert urls == [reader.PRICES, WSS + SPOT_STREAMS]
    assert outgoing == [dict(op="subscribe", channel="prices"), dict(op="pong")]
