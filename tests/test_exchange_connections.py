"""Real account locks and persisted sandbox orders, with only the remote I/O mocked."""

import asyncio
import hashlib
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import create_autospec
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange import access, demo_records, order_center, order_history
from fd_paper_trading.paper_exchange.demo_records import DemoRun, SandboxOrder
from fd_paper_trading.paper_exchange.models import Wallet
from fd_paper_trading.paper_exchange.order_receipts import merge_receipt
from fd_paper_trading.paper_exchange.sandbox import Sandbox, SandboxError, Snapshot
from fd_paper_trading.paper_exchange.venue_models import VenueOrder, scoped
from test_exchange_developer import api, auth, payload
from test_exchange_security import PASSWORD, api_token, profile
from test_paper_exchange import BASE, order, submit, user, venue, wallet

PATH = BASE + "/connections"
BINANCE = "/binance/orders"
OKX = "/okx/orders"
VERIFY = {"current_password": PASSWORD}
KEY, SECRET, PASSPHRASE = "fixture-public-key", "fixture-private-secret", "fixture-passphrase"


@pytest.fixture(autouse=True)
def remote(monkeypatch):
    # Never use the operator's environment or contact a real account.
    for name in ("BINANCE", "OKX"):
        for field in ("OWNER", "KEY", "SECRET", "PASSPHRASE", "ENABLED", "SITE", "SYMBOLS", "STREAM"):
            monkeypatch.delenv(f"FD_SANDBOX_{name}_{field}", raising=False)
    client = create_autospec(Sandbox, instance=True, spec_set=True)
    for method in ("check", "instruments", "validate_order", "place", "fetch", "cancel"):
        monkeypatch.setattr(Sandbox, method, getattr(client, method))
    client.check.return_value = None
    client.instruments.return_value = []
    client.place.return_value = Snapshot("open", "1234", "0")
    client.fetch.return_value = Snapshot("partial", "1234", "0.001")
    client.cancel.return_value = Snapshot("cancel_pending", "1234")
    return client


def configure(monkeypatch, owner, name="BINANCE"):
    for field, value in dict(OWNER=owner, KEY=KEY, SECRET=SECRET, ENABLED="1").items():
        monkeypatch.setenv(f"FD_SANDBOX_{name}_{field}", value)
    if name == "OKX":
        monkeypatch.setenv("FD_SANDBOX_OKX_PASSPHRASE", PASSPHRASE)


def intent(**changes):
    return dict(request_id=str(uuid4()), symbol="BTCUSDT", side="BUY", quantity="0.002", price="50000") | VERIFY | changes


def test_demo_directory_preserves_site_bindings_without_constructing_clients(monkeypatch):
    owner = uuid4()
    configure(monkeypatch, str(owner), "OKX")

    def unexpected_client(*args, **kwargs):
        pytest.fail("A read-only directory constructed a trading client")

    monkeypatch.setattr(Sandbox, "__init__", unexpected_client)
    assert order_center._directory(uuid4()) == []
    legacy = hashlib.sha256(KEY.encode()).hexdigest()
    assert order_center._directory(owner) == [(True, legacy, "okx", "global", None, True)]
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "us")
    regional = hashlib.sha256(f"okx-demo:us\0{KEY}".encode()).hexdigest()
    assert order_center._directory(owner) == [(True, regional, "okx", "us", None, True)]
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "invalid")
    assert order_center._directory(owner) == []


@pytest.mark.parametrize("model", [SandboxOrder, VenueOrder])
def test_cumulative_receipts_preserve_partial_fills_and_freeze_the_terminal_state(model):
    order = model(status="submitting")
    merge_receipt(order, Snapshot("partial", "1", "0.2"), "1")
    merge_receipt(order, Snapshot("cancel_pending", "1"), "1")
    assert order.status == "cancel_pending" and order.filled == "0.2"
    merge_receipt(order, Snapshot("canceled", "1", "0.3"), "1")
    for late in (Snapshot("canceled", "2", "0.3"), Snapshot("partial", "1", "0.4"),
                 Snapshot("canceled", "1", "0.1"), Snapshot("filled", "1", "1")):
        with pytest.raises(ValueError):
            merge_receipt(order, late, "1")
        assert (order.status, order.venue_order_id, order.filled) == ("canceled", "1", "0.3")


def _record(model, owner, index, *, status="canceled", at=10, binding="first"):
    common = dict(request_id=UUID(int=index), binding=binding, client_id=uuid4().hex, venue_order_id=str(index),
                  created_at=at, status=status, filled="0")
    fields = dict(symbol="BTCUSDT", side="BUY", quantity="1", price="10")
    if model is SandboxOrder:
        return model(user_id=owner, venue="okx", updated_at=at, **fields, **common)
    return model(owner=owner, fields=fields, notional=Decimal("10"), **common)


@pytest.mark.parametrize("model", [SandboxOrder, VenueOrder])
async def test_single_snapshot_keeps_all_active_orders_and_30_newest_scoped_receipts(venue, model):
    sessions = venue.app.state.db.session_factory
    owner = UUID((await call(venue))["owner_id"])
    other = UUID((await call(venue, headers=await user(venue.client)))["owner_id"])
    account = SimpleNamespace(owner=owner, binding="first")
    async with sessions() as db:
        db.add_all(_record(model, owner, i) for i in range(1, 34))
        db.add(_record(model, other, 1, at=100))
        if model is VenueOrder:
            db.add(_record(model, owner, 50, binding="second", at=100))
        pending = _record(model, owner, 40, status="cancel_pending", at=20)
        db.add_all([pending, _record(model, owner, 41, status="unknown", at=1),
                    _record(model, owner, 42, status="open", at=2)])
        await db.commit()
        # Keep a stale instance in the identity map while another worker settles it.
        async with sessions() as worker:
            order = await worker.get(model, (owner, pending.request_id))
            order.status = "canceled"
            await worker.commit()
        assert pending.status == "cancel_pending"
        reads = []
        event.listen(db.sync_session, "do_orm_execute", reads.append)
        if model is SandboxOrder:
            rows = await demo_records.public_orders(db, owner)
        else:
            query = order_history.visible_orders(model, scoped(model, account))
            rows = [row.public() for row in await db.scalars(query)]
        assert len(reads) == 1
        assert [row["request_id"].int for row in rows] == [42, 41, 40, *range(33, 4, -1)]
        assert rows[2]["status"] == "canceled"


async def test_proof_joins_by_owner_and_request_without_falling_back_to_earlier_success(venue):
    owner = UUID((await call(venue))["owner_id"])
    other = UUID((await call(venue, headers=await user(venue.client)))["owner_id"])
    now = access.now()
    async with venue.app.state.db.session_factory() as db:
        for i in (1, 2):
            start = now - 10 + i
            db.add(DemoRun(user_id=owner, request_id=UUID(int=i), session_id=uuid4(), binding="first",
                           proposal=dict(price="10", quantity="1"), started_at=start,
                           observed_at=start + 1, cancel_at=start + 2, finished_at=start + 3))
        db.add_all([_record(SandboxOrder, owner, 1), _record(SandboxOrder, other, 2)])
        await db.commit()
        reads = []
        event.listen(db.sync_session, "do_orm_execute", reads.append)
        latest = await demo_records.latest(db, owner)
        assert len(reads) == 1
        assert latest["request_id"] == UUID(int=2)
        assert (latest["result"], latest["status"]) == ("failed", "unknown")
        assert (await demo_records.result(db, owner, UUID(int=1)))["result"] == "passed"
        assert len(reads) == 2
        assert await demo_records.latest(db, other) is None


async def call(v, path="", body=None, *, headers=None, status=200, code=None):
    headers = v.auth if headers is None else headers
    if body is None:
        result = await v.client.get(PATH + path, headers=headers)
    else:
        if path in (BINANCE, OKX) and "review_id" not in body:
            info = await v.client.get(PATH, headers=headers)
            current = info.json().get("connections", []) if info.status_code == 200 else []
            review = next((c["review_id"] for c in current if path.startswith("/" + c["venue"])), None)
            body = {**body, "review_id": review or "0" * 64}
        result = await v.client.post(PATH + path, headers=headers, json=body)
    assert result.status_code == status, (path, result.text)
    if status == 200:
        assert "no-store" in result.headers["cache-control"]
    for value in (PASSWORD, KEY, SECRET, PASSPHRASE):
        assert value not in result.text
    data = result.json()
    if code:
        assert data["error"]["code"] == code
    return data


async def test_sandbox_is_owner_only_and_developer_trade_scope_remains_local(venue, monkeypatch, remote):
    v = venue
    owner = (await call(v))["owner_id"]
    configure(monkeypatch, owner)
    developer = auth(await api(v, v.auth, "/keys", payload("trade")))
    legacy = await api_token(v, v.auth)
    body = intent()
    path = BINANCE + "/" + body["request_id"]
    for headers, status in (({}, 401), (developer, 401), (legacy, 403)):
        for url, data in (("", None), ("/binance/check", {}), (BINANCE, body),
                          (path + "/refresh", {}), (path + "/cancel", VERIFY)):
            await call(v, url, data, headers=headers, status=status)
    await api(v, developer, "/orders", order(venue="binance"), status=422)
    await submit(v, order(execution_mode="sandbox"), status=422)
    await call(v, BINANCE, intent(current_password="incorrect"), status=403, code="incorrect_password")
    remote.place.assert_not_awaited()
    placed = await call(v, BINANCE, body)
    await call(v, path + "/cancel", {"current_password": "incorrect"}, status=403, code="incorrect_password")
    other = await user(v.client)
    page = await call(v, headers=other)
    assert page["owner_id"] != owner and not page["orders"]
    assert not any(c["configured"] or c["enabled"] for c in page["connections"])
    await call(v, "/binance/check", {}, headers=other, status=403, code="sandbox_not_configured")
    await call(v, BINANCE, body, headers=other, status=403, code="sandbox_not_configured")
    for suffix, data in (("/refresh", {}), ("/cancel", VERIFY)):
        await call(v, path + suffix, data, headers=other, status=404, code="sandbox_not_found")
    assert (await call(v))["orders"] == [placed]
    remote.place.assert_awaited_once()
    for method in (remote.check, remote.cancel, remote.fetch):
        method.assert_not_awaited()


async def test_only_allowlisted_demo_spot_orders_and_server_credentials(venue, monkeypatch, remote):
    v = venue
    # Invalid request bodies consume quota too. Test validation independently of the burst limit.
    v.app.state.exchange_limiter = RateLimiter(rate=5, burst=30)
    state = await call(v)
    assert {c["venue"] for c in state["connections"]} == {"binance", "okx"}
    assert not any(c["configured"] or c["enabled"] for c in state["connections"])
    await call(v, BINANCE, intent(), status=403, code="sandbox_not_configured")
    configure(monkeypatch, state["owner_id"], "OKX")
    monkeypatch.delenv("FD_SANDBOX_OKX_PASSPHRASE")
    await call(v, "/okx/check", {}, status=403, code="sandbox_not_configured")
    configure(monkeypatch, state["owner_id"])
    await call(v, "/production/orders", intent(), status=422)
    for name, value in (
        ("venue", "okx"), ("execution_mode", "live"), ("environment", "production"),
        ("url", "https://example.invalid"), ("key", KEY), ("owner_id", str(uuid4())),
        ("symbol", "EURUSD"), ("side", "LONG"), ("price", "0"), ("quantity", "-1"),
        ("price", "1e6"), ("quantity", 1), ("quantity", "0.000000001"),
    ):
        await call(v, BINANCE, intent(**{name: value}), status=422)
    assert not (await call(v))["orders"]
    remote.check.assert_not_awaited()
    remote.place.assert_not_awaited()


async def test_order_reserved_before_io_and_never_resent_on_conflicting_or_concurrent_retry(
    venue, monkeypatch, remote,
):
    v = venue
    owner = (await call(v))["owner_id"]
    for name in ("BINANCE", "OKX"):
        configure(monkeypatch, owner, name)
    body = intent()

    async def observe_reservation(client_id, symbol, side, quantity, price):
        # Use another HTTP request/DB session while the original submit is
        # awaiting the exchange. Its receipt must be durable and the lock free.
        async with asyncio.timeout(10):
            [pending] = (await call(v))["orders"]
            assert pending["status"] == "submitting" and pending["client_id"] == client_id
            assert await call(v, BINANCE, body) == pending
        return Snapshot("open", "1234", "0")

    remote.place.side_effect = observe_reservation
    placed = await call(v, BINANCE, body)
    assert placed["status"] == "open" and placed["venue"] == "binance"
    assert placed["request_id"] == body["request_id"] and placed["venue_order_id"] == "1234"
    assert len(placed["client_id"]) == 32 and placed["client_id"].isalnum()
    assert await call(v, BINANCE, body) == placed
    await call(v, BINANCE, body | {"quantity": "0.003"}, status=409, code="sandbox_conflict")
    await call(v, OKX, body, status=409, code="sandbox_conflict")
    remote.place.assert_awaited_once_with(placed["client_id"], "BTCUSDT", "BUY", "0.002", "50000")
    async with v.app.state.db.session_factory() as db:
        assert await db.get(Wallet, UUID(owner)) is None


async def test_timeout_reconciles_by_original_client_id_without_touching_paper_funds(
    venue, monkeypatch, remote, caplog,
):
    v = venue
    before = await wallet(v)
    configure(monkeypatch, before["user"]["id"], "OKX")
    assert (await call(v, "/okx/check", {}))["ok"] is True
    remote.check.assert_awaited_once()
    remote.place.side_effect = SandboxError("unavailable")
    body = intent(symbol="ETHUSDT", side="SELL", price="3100")
    placed = await call(v, OKX, body)
    assert placed["status"] == "unknown" and placed["venue_order_id"] is None
    assert await call(v, OKX, body) == placed
    remote.place.assert_awaited_once_with(placed["client_id"], "ETHUSDT", "SELL", "0.002", "3100")
    path = OKX + "/" + body["request_id"]
    remote.fetch.side_effect = [SandboxError("not_found"), remote.fetch.return_value]
    await call(v, path + "/refresh", {}, status=404, code="sandbox_not_found")
    assert (await call(v))["orders"] == [placed]
    partial = await call(v, path + "/refresh", {})
    assert partial["status"] == "partial" and Decimal(partial["filled"]) == Decimal("0.001")
    assert partial["venue_order_id"] == "1234"
    assert remote.fetch.await_count == 2
    assert remote.fetch.await_args.args == (placed["client_id"], "ETHUSDT", None)
    assert remote.fetch.await_args.kwargs["expected"]["price"] == placed["price"]
    assert (await call(v))["orders"] == [partial]
    assert before == await wallet(v)
    events = (await profile(v, v.auth))["events"]
    for value in (PASSWORD, KEY, SECRET, PASSPHRASE):
        assert value not in str((events, caplog.text, list(v.app.state.telemetry.recent.rows)))


async def test_review_never_switches_sites_or_policies_between_confirm_and_send(venue, monkeypatch, remote):
    v = venue
    owner = (await call(v))["owner_id"]
    configure(monkeypatch, owner, "OKX")
    info = (await call(v))["connections"]
    review = next(c["review_id"] for c in info if c["venue"] == "okx")
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "us")
    await call(v, OKX, intent(review_id=review), status=409, code="sandbox_conflict")
    monkeypatch.setenv("FD_SANDBOX_OKX_SITE", "global")
    monkeypatch.setenv("FD_SANDBOX_OKX_SYMBOLS", "BTCUSDT")
    await call(v, OKX, intent(review_id=review), status=409, code="sandbox_conflict")
    remote.validate_order.side_effect = lambda *_: monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "0")
    assert (await call(v, OKX, intent()))["status"] == "rejected"
    remote.place.assert_not_awaited()


async def test_rotated_credentials_cannot_manage_an_order_on_another_account(venue, monkeypatch, remote):
    v = venue
    configure(monkeypatch, (await call(v))["owner_id"])
    placed = await call(v, BINANCE, intent())
    path = BINANCE + "/" + placed["request_id"]
    monkeypatch.setenv("FD_SANDBOX_BINANCE_KEY", "a-different-account-key")
    await call(v, path + "/refresh", {}, status=409, code="sandbox_conflict")
    await call(v, path + "/cancel", VERIFY, status=409, code="sandbox_conflict")
    remote.fetch.assert_not_awaited()
    remote.cancel.assert_not_awaited()
    assert (await call(v))["orders"] == [placed]


@pytest.mark.parametrize("outcome", ["filled", "canceled"])
async def test_disabled_trading_still_allows_cancel_and_a_late_fill_wins(venue, monkeypatch, remote, outcome):
    v = venue
    configure(monkeypatch, (await call(v))["owner_id"], "OKX")
    placed = await call(v, OKX, intent())
    path = OKX + "/" + placed["request_id"]
    monkeypatch.setenv("FD_SANDBOX_OKX_ENABLED", "0")
    config = next(c for c in (await call(v))["connections"] if c["venue"] == "okx")
    assert config["configured"] and not config["enabled"]
    await call(v, OKX, intent(), status=403, code="sandbox_disabled")
    remote.place.assert_awaited_once()
    pending = await call(v, path + "/cancel", VERIFY)
    assert pending["status"] == "cancel_pending"
    remote.fetch.assert_not_awaited()
    assert (await call(v))["orders"] == [pending]
    filled = "0.002" if outcome == "filled" else "0.001"
    remote.fetch.return_value = Snapshot(outcome, "1234", filled)
    terminal = await call(v, path + "/refresh", {})
    assert terminal["status"] == outcome and Decimal(terminal["filled"]) == Decimal(filled)
    await call(v, path + "/cancel", VERIFY, status=409, code="sandbox_terminal")
    remote.cancel.assert_awaited_once_with(placed["client_id"], "BTCUSDT", "1234")
    assert (await call(v))["orders"] == [terminal]


async def test_restricted_and_invalid_credentials_stay_off_the_wire(venue, monkeypatch, remote):
    v = venue
    configure(monkeypatch, (await call(v))["owner_id"])
    remote.check.side_effect = SandboxError("restricted")
    await call(v, "/binance/check", {}, status=403, code="sandbox_restricted")
    monkeypatch.setenv("FD_SANDBOX_BINANCE_KEY", "malformed\nkey")
    assert not any(c["configured"] for c in (await call(v))["connections"])
    await call(v, BINANCE, intent(), status=403, code="sandbox_not_configured")
    remote.place.assert_not_awaited()


async def test_inconsistent_snapshots_cannot_overwrite_a_fill(venue, monkeypatch, remote):
    v = venue
    configure(monkeypatch, (await call(v))["owner_id"])
    remote.place.return_value = Snapshot("partial", "1234", "0.001")
    partial = await call(v, BINANCE, intent())
    path = BINANCE + "/" + partial["request_id"] + "/refresh"
    for bad in (Snapshot("filled", "9876", "0.002"), Snapshot("open", "1234", "0"),
                Snapshot("filled", "1234", "0.0015"), Snapshot("partial", "1234", "0.003")):
        remote.fetch.return_value = bad
        await call(v, path, {}, status=503, code="sandbox_unavailable")
    [saved] = (await call(v))["orders"]
    for key in ("status", "venue_order_id", "filled", "client_id"):
        assert saved[key] == partial[key]


async def test_interrupted_placement_is_reconciled_without_a_second_post(venue, monkeypatch, remote):
    v = venue
    configure(monkeypatch, (await call(v))["owner_id"])
    body = intent()
    remote.place.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await call(v, BINANCE, body)
    pending = await call(v, BINANCE, body)
    assert pending["status"] == "submitting"
    path = BINANCE + "/" + body["request_id"]
    await call(v, path + "/refresh", {}, status=409, code="sandbox_busy")
    from fd_paper_trading.paper_exchange import access

    monkeypatch.setattr(access, "now", lambda: pending["created_at"] + 31)
    restored = await call(v, path + "/refresh", {})
    assert restored["client_id"] == pending["client_id"] and restored["status"] == "partial"
    remote.cancel.side_effect = SandboxError("unavailable")
    assert (await call(v, path + "/cancel", VERIFY))["status"] == "cancel_pending"
    await call(v, path + "/cancel", VERIFY, status=409, code="sandbox_busy")
    assert (await call(v, BINANCE, body))["status"] == "cancel_pending"
    remote.place.assert_awaited_once()
    remote.cancel.assert_awaited_once()
    remote.fetch.assert_awaited_once()
    assert remote.fetch.await_args.args == (pending["client_id"], "BTCUSDT", None)
    assert remote.fetch.await_args.kwargs["expected"]["quantity"] == body["quantity"]
