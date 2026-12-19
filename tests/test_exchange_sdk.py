"""The installable Python SDK speaks only to the local practice API."""

import json
import runpy
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

SDK = Path(__file__).resolve().parents[1] / "sdk" / "python"
KEY = "fdp_" + "a" * 43


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import fd_paper_sdk

    return fd_paper_sdk


@pytest.fixture
def transport(monkeypatch):
    init = httpx.Client

    def install(handler):
        def build(**kwargs):
            assert kwargs["trust_env"] is False
            assert kwargs["follow_redirects"] is False
            return init(**kwargs, transport=httpx.MockTransport(handler))

        monkeypatch.setattr(httpx, "Client", build)

    return install


def test_confine_transport_and_paths(sdk, transport):
    seen = []

    def handler(request):
        assert request.url.scheme == "http" and request.url.host == "127.0.0.1"
        assert request.url.path.startswith("/api/v1/exchange/developer/")
        assert request.headers["authorization"] == "Bearer " + KEY
        assert KEY not in str(request.url) and KEY.encode() not in request.content
        seen.append(request)
        return httpx.Response(200, json={"time": 50})

    transport(handler)
    for port in (38981, 39081, 39181):
        with sdk.PaperClient(KEY, port=port) as client:
            assert client.markets("BTCUSDT", timeframe="4h", limit=7)["time"] == 50
            assert seen[-1].url.port == port
            assert dict(seen[-1].url.params) == {"symbol": "BTCUSDT", "timeframe": "4h", "limit": "7"}
            client.portfolio()
            client.orders(status="PENDING", before=123)
            assert dict(seen[-1].url.params) == {"status": "PENDING", "before": "123"}
            client.order("copy-1")
            with pytest.raises(ValueError):
                client.order("../../admin/users")
            with pytest.raises(ValueError):
                client.markets(KEY)
            with pytest.raises(ValueError):
                client.cancel_order("https://invalid.example/", request_id=uuid4())
    assert len(seen) == 12
    for port in (1, 38982, 38981.0, "38981@invalid.example", None):
        with pytest.raises(ValueError):
            sdk.PaperClient(KEY, port=port)
    for key in ("", "fdt_" + "x" * 43, KEY + "\n", "Bearer " + KEY):
        with pytest.raises(ValueError):
            sdk.PaperClient(key)


def test_order_commands_retain_explicit_request_id_after_timeout(sdk, transport):
    calls = []
    rid, ident = uuid4(), uuid4()

    def handler(request):
        calls.append((request.url.path, json.loads(request.content)))
        assert request.method == "POST" and KEY not in str(request.url)
        if len(calls) == 1:
            raise httpx.ReadTimeout("uncertain outcome")
        return httpx.Response(200, json={"id": str(ident), "replayed": True})

    transport(handler)
    with sdk.PaperClient(KEY) as client:
        intent = dict(request_id=rid, product="spot", symbol="BTCUSDT", side="BUY",
                      quantity="0.001", limit_price="20000", quoted_at=100)
        with pytest.raises(httpx.ReadTimeout):
            client.place_order(**intent)
        assert len(calls) == 1
        assert client.place_order(**intent)["replayed"]
        assert calls[0] == calls[1]
        assert calls[0][1] == intent | {"request_id": str(rid)}
        cancel, close = uuid4(), uuid4()
        client.cancel_order(ident, request_id=cancel)
        assert calls[2][0].endswith(f"/orders/{ident}/cancel")
        assert calls[2][1] == {"request_id": str(cancel)}
        client.close_order(str(ident), request_id=close, quoted_at=101, quantity="0.001")
        assert calls[3][0].endswith(f"/orders/{ident}/close")
        assert calls[3][1] == {"request_id": str(close), "quoted_at": 101, "quantity": "0.001"}


def test_no_redirect_no_retry_and_sanitized_errors(sdk, transport):
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(307, headers={"Location": "https://invalid.example/"})
        if len(requests) == 3:
            return httpx.Response(401, json={"error": {"code": KEY}})
        return httpx.Response(429, json={"error": {"code": "rate_limited", "message": KEY}})

    transport(handler)
    with sdk.PaperClient(KEY) as client:
        for status, code in [(307, "http_error"), (429, "rate_limited"), (401, "http_error")]:
            with pytest.raises(sdk.PaperError) as exc:
                client.portfolio()
            assert exc.value.status_code == status and exc.value.code == code
            assert KEY not in repr(exc.value)
    assert len(requests) == 3


def test_example_never_posts(sdk, transport, monkeypatch, capsys):
    calls = []

    def handler(request):
        assert request.method == "GET"
        calls.append(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json={
            "time": 100, "markets": [{"symbol": "BTCUSDT", "price": "45000"}],
            "equity": "10000", "items": [],
        })

    transport(handler)
    monkeypatch.setenv("FD_PAPER_KEY", KEY)
    runpy.run_path(str(SDK / "example.py"), run_name="__main__")
    assert calls == ["markets", "portfolio", "orders"]
    assert KEY not in capsys.readouterr().out
