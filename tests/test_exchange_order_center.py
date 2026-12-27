"""Real isolated PostgreSQL, in-process HTTP, no exchange network or credential store."""
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.api.routes.exchange_order_center import Filters
from fd_paper_trading.paper_exchange import order_center

from fd_paper_trading.paper_exchange.sandbox import SandboxError, Snapshot
from fd_paper_trading.paper_exchange.service import Exchange
from fd_paper_trading.paper_exchange.venue_client import VenueError
from test_exchange_connections import BINANCE, VERIFY, call, configure as enable, intent, remote
from test_exchange_developer import api, auth, payload
from test_exchange_risk import Samples, future
from test_exchange_security import api_token
from test_exchange_venue_accounts import configure, entry, event
from test_exchange_venue_execution import account, armed, desk, post, sync_fills, ticket
from test_paper_exchange import BASE, NOW, command, order, submit, user, venue, wallet

PATH = BASE + "/order-center"


async def read(v, path="", expected=200, headers=None, **params):
    result = await v.client.get(PATH + path, params=params, headers=v.auth if headers is None else headers)
    assert result.status_code == expected, result.text
    if expected == 200:
        assert "no-store" in result.headers["cache-control"]
    for key in ('"binding":', '"read_key"', 'dummy-', 'fixture-', '123456789', '"credential"'):
        assert key not in result.text
    return result.json()


async def test_fill_between_select_and_hydration_never_mixes_snapshots(venue, monkeypatch):
    tape = Samples(venue)
    tape.publish(0, 1000)
    await submit(venue, future(quantity="1", margin_mode="isolated", limit_price="990"))
    [before] = (await read(venue))["items"]
    assert before["status"] == "PENDING" and Decimal(before["filled"]) == 0
    select_rows = order_center._select

    async def settle_between_queries(*args, **kwargs):
        rows = await select_rows(*args, **kwargs)
        tape.publish(1, 980)
        await tape.settle()  # a second transaction commits while the first is still open
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(order_center, "_select", settle_between_queries)
        assert (await read(venue))["items"] == [before]
    [after] = (await read(venue))["items"]
    assert after["status"] == "ACTIVE" and Decimal(after["filled"]) == 1

    checks = []
    load = order_center.order_evidence.load

    async def check_snapshot(view, *args, **kwargs):
        checks.append((await view.session.scalar(text("SHOW transaction_isolation")),
                       await view.session.scalar(text("SHOW transaction_read_only"))))
        return await load(view, *args, **kwargs)

    monkeypatch.setattr(order_center.order_evidence, "load", check_snapshot)
    assert (await read(venue, "/paper/" + before["reference"]))["order"] == after
    await read(venue, "/quality")
    assert checks == [("repeatable read", "on")] * 2


async def test_session_owner_and_local_order_lifecycle(venue):
    v = venue
    assert not (await read(v))["items"]
    await submit(v, order())
    item, = (await read(v))["items"]
    assert item["origin"] == item["environment"] == "paper"
    assert not item["recoverable"] and not item["attention"]
    assert item["status"] == "FILLED" and Decimal(item["filled"]) == Decimal("0.01")
    path = "/paper/" + item["reference"]
    detail = await read(v, path)
    assert detail["order"] == item and detail["events"][0]["kind"] == "BUY"
    assert Decimal(detail["fees"][0]["amount"]) < 0
    assert detail["attributed"] == item["filled"]
    trace = detail["diagnostics"]
    assert trace["next"] == "none" and trace["reason"] is None
    assert [(s["stage"], s["state"]) for s in trace["steps"]] == [
        ("market", "recorded"), ("submission", "recorded"), ("fills", "recorded"), ("ledger", "recorded"),
    ]
    assert trace["steps"][-1]["reference"] == detail["events"][0]["event_id"]
    other = await user(v.client)
    assert not (await read(v, headers=other))["items"]
    await read(v, path, 404, other)
    developer = auth(await api(v, v.auth, "/keys", payload("trade")))
    for headers, status in (({}, 401), (developer, 401), (await api_token(v, v.auth), 403)):
        await read(v, "", status, headers)
        await read(v, path, status, headers)
    await read(v, expected=422, before="malformed")
    await read(v, expected=422, limit=1000)
    await read(v, expected=422, binding="other")
    assert (await v.client.post(PATH + path, headers=v.auth, json={})).status_code == 405


@pytest.mark.parametrize("multiple", [False, True])
async def test_cancelled_residual_keeps_child_liquidation_in_attention(venue, multiple):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000, depth=1)
    child = await submit(v, future(quantity="3" if multiple else "2", margin_mode="isolated", limit_price="1001"))
    parent = child["execution"]["parent_id"]
    if multiple:
        tape.publish(1, 950, depth=1)
        await tape.settle()
    await command(v, f"/orders/{parent}/cancel")
    assert not (await read(v, view="attention", q=parent))["items"]
    # Only the higher entry breaches in the two-child case.
    tape.publish(2, 880 if multiple else 800)
    await tape.settle()
    detail = await read(v, "/paper/" + parent)
    [summary] = (await read(v, q=parent))["items"]
    assert (await read(v, view="attention", q=parent))["items"] == [summary]
    assert summary == detail["order"] and summary["status"] == "CANCELLED"
    assert detail["diagnostics"]["next"] == "review_liquidation"
    assert summary["active"] == multiple and summary["attention"] == "liquidated"
    assert (await read(v, view="open" if multiple else "closed", limit=1))["items"] == [summary]
    assert [e["kind"] for e in detail["events"]] == [
        "HOLD", "OPEN", *(["OPEN"] if multiple else []), "CANCEL", "LIQUIDATED",
    ]


@pytest.mark.parametrize("symbol,quote,mark", [("USDJPY", "JPY", 149), ("XAUUSD", "USD", 2500), ("BTCUSDT", "USDT", 1000)])
async def test_local_prices_use_pair_currency_and_fees_remain_in_usdt(venue, symbol, quote, mark):
    v = venue
    tape = Samples(v)
    tape.publish(0, mark, symbol)
    await submit(v, order(symbol=symbol, quantity="2", limit_price=str(mark + 1)))
    [item] = (await read(v))["items"]
    detail = await read(v, "/paper/" + item["reference"])
    assert item["quote"] == quote and detail["order"] == item
    assert Decimal(item["price"]) == mark + 1
    [fill] = detail["events"]
    assert Decimal(fill["price"]) == Decimal(fill["levels"][0]["price"]) == mark + 1
    assert fill["fee_asset"] == detail["fees"][0]["asset"] == "USDT"


async def test_disconnection_partial_cancel_race_single_order_and_no_cross_environment_lookup(venue, remote, monkeypatch):
    v = venue
    owner = (await call(v))["owner_id"]
    enable(monkeypatch, owner)
    remote.place.side_effect = SandboxError("unavailable")
    body = intent()
    rid = body["request_id"]
    placed = await call(v, BINANCE, body)
    assert placed["status"] == "unknown"
    assert (await call(v, BINANCE, body)) == placed
    path = BINANCE + "/" + rid
    info, = (await read(v, view="attention"))["items"]
    assert info["quote"] == "USDT"
    assert info["recoverable"] and info["attention"] == "unknown" and info["venue"] == "binance"
    await read(v, "/live/" + rid, 404)
    ambiguous = (await read(v, "/demo/" + rid))["diagnostics"]
    assert ambiguous["reason"] == "unknown" and ambiguous["next"] == "verify_order"
    assert [s["state"] for s in ambiguous["steps"]] == ["recorded", "waiting"]
    for _ in range(2):
        await call(v, path + "/refresh", {})
    await call(v, path + "/cancel", VERIFY)
    pending, = (await read(v, view="attention"))["items"]
    assert pending["attention"] == "cancel_pending"
    remote.fetch.return_value = Snapshot("filled", "1234", "0.002")
    await call(v, path + "/refresh", {})
    assert not (await read(v, view="attention"))["items"]
    page = await read(v, environment="demo", view="closed", venue="binance", symbol="BTCUSDT", q="1234")
    item, = page["items"]
    assert item["status"] == "filled" and not item["recoverable"]
    detail = await read(v, "/demo/" + rid)
    assert detail["order"] == item and not detail["fees"] and detail["attributed"] is None
    assert [s["stage"] for s in detail["diagnostics"]["steps"]] == ["submission", "receipt"]
    assert [e["status"] for e in detail["events"]] == ["submitting", "unknown", "partial", "cancel_pending", "filled"]
    remote.place.assert_awaited_once()
    remote.cancel.assert_awaited_once()
    assert (await read(v, q=placed["client_id"]))["items"] == [item]
    assert (await read(v, q=rid))["items"] == [item]


async def test_partial_children_and_copy_events_group_before_pagination(venue):
    v = venue
    market = (await v.client.get(BASE + "/markets?symbol=BTCUSDT")).json()
    ask = market["detail"]["book"]["asks"][0]
    size = Decimal(str(ask["quantity"])) + Decimal("0.01")
    child = await submit(v, order(quantity=str(size), limit_price=ask["price"]))
    parent = child["execution"]["parent_id"]
    partial, = (await read(v, view="open"))["items"]
    assert partial["reference"] == parent and partial["status"] == "PARTIAL"
    assert Decimal(partial["quantity"]) == size
    await command(v, f"/orders/{parent}/cancel")
    final = await read(v, "/paper/" + parent)
    assert [e["kind"] for e in final["events"]] == ["HOLD", "BUY", "CANCEL"]
    assert final["order"]["status"] == "CANCELLED"
    assert not (await read(v, view="open"))["items"]
    await command(v, "/copies", leader="kai", budget="1000", fixed="200", mirror=True, quoted_at=NOW)
    copied = (await read(v, source="copy"))["items"]
    assert copied and all(row["reference"].startswith("copy-") for row in copied)
    seen, params = [], {"limit": 1}
    while True:
        result = await read(v, **params)
        single, = result["items"]
        assert single not in seen
        seen.append(single)
        if not result["before"]:
            break
        params["before"] = result["before"]
    assert len(seen) == len(copied) + 1


def remote_order(**changes):
    return event("order", **(dict(id="42", product="spot", quantity="0.001", filled="0.001", price="50000",
                                  fee=None, fee_asset=None) | changes))


def fill(**changes):
    return event("fill", **(dict(id="77", order_id="42", product="spot", quantity="0.001", price="50000") | changes))


async def test_overlapping_reports_only_append_real_transitions(account):
    v = account

    async def report(offset, status, amount):
        v.client_stub.read.return_value.update(events=[
            remote_order(at=1790000000 + offset, status=status, filled=amount),
        ])
        await post(v, "sync")

    await report(0, "partial", "0.0004")
    row, = (await read(v, environment="live"))["items"]
    path = "/imported/" + row["reference"]
    await report(1, "partial", "0.0004")
    await report(2, "partial", "0.000400")
    await report(3, "open", "0")
    await report(4, "partial", None)
    await report(5, "partial", "0.0003")
    details = await read(v, path)
    assert len(details["events"]) == 1
    assert details["order"]["status"] == "partial" and Decimal(details["order"]["filled"]) == Decimal("0.0004")
    await report(6, "partial", "0.0007")
    await report(7, "filled", "0.001")
    await report(8, "filled", "0.0010")
    details = await read(v, path)
    assert [(e["operation"], e["status"], e["filled"]) for e in details["events"]] == [
        ("sync", "partial", "0.0004"), ("sync", "partial", "0.0007"), ("sync", "filled", "0.001"),
    ]
    assert (await desk(v))["matched"]


async def test_live_import_exact_ids_fees_and_duplicate_sync_with_same_number_in_two_products(armed):
    v = armed
    body = ticket()
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    await post(v, "orders", body)
    item, = (await read(v, environment="live", view="attention"))["items"]
    assert item["attention"] == "fill_mismatch"
    events = [remote_order(), fill(quantity="0.0004"), fill(id="78", quantity="0.0006", fee="0.00001", fee_asset="BTC"),
              remote_order(product="swap", quantity="1", filled="1"), fill(product="swap", quantity="1", fee="-2"),
              fill(id="79", order_id=None), fill(id="80", symbol="ETHUSDT"), fill(id="81", order_id="7")]
    v.client_stub.read.return_value.update(events=events)
    for _ in range(2):
        await post(v, "sync")
    rows = (await read(v, environment="live", q="42"))["items"]
    assert len(rows) == 2 and all(not r["attention"] for r in rows)
    by_kind = {item["origin"]: item for item in rows}
    assert set(by_kind) == {"live", "imported"}
    assert by_kind["live"]["product"] == "spot"
    assert by_kind["imported"]["product"] == "swap"
    info = await read(v, "/live/" + body["request_id"])
    assert Decimal(info["attributed"]) == Decimal("0.001")
    assert [e["event_id"] for e in info["events"] if e.get("fill")] == ["77", "78"]
    assert info["fees"] == [{"asset": "BTC", "amount": "0.00001"}, {"asset": "USDT", "amount": "-0.01"}]
    imported = await read(v, "/imported/" + by_kind["imported"]["reference"])
    assert not imported["order"]["recoverable"] and imported["attributed"] == "1"
    assert imported["fees"] == [{"asset": "USDT", "amount": "-2"}]
    assert imported["diagnostics"]["steps"][0]["stage"] == "receipt"
    assert imported["diagnostics"]["next"] == "reconcile"
    assert len(imported["events"]) == 2
    assert await wallet(v) == v.initial


async def test_lost_acknowledgement_links_only_verified_original_and_never_resubmits(armed):
    v = armed
    body = ticket()
    v.client_stub.place.side_effect = VenueError("unavailable")
    await post(v, "orders", body, 409)
    before = (await desk(v))["orders"][0]
    v.client_stub.read.return_value.update(events=[
        remote_order(client_id=before["client_id"]), fill(),
    ])
    await post(v, "sync")
    unified, = (await read(v, environment="live"))["items"]
    assert unified["origin"] == "live" and unified["status"] == "unknown" and unified["recoverable"]
    assert unified["venue_order_id"] == "42"
    v.client_stub.fetch.assert_not_awaited()
    v.client_stub.fetch.return_value = Snapshot("filled", "42", "0.001")
    await post(v, "orders/" + body["request_id"] + "/refresh")
    complete, = (await read(v, environment="live"))["items"]
    assert complete["reference"] == unified["reference"] and not complete["attention"]
    assert complete["status"] == "filled" and not complete["recoverable"]
    v.client_stub.place.assert_awaited_once()
    v.client_stub.fetch.assert_awaited_once()
    assert v.client_stub.fetch.await_args.args[0] == before["client_id"]
    assert await wallet(v) == v.initial


async def test_same_number_on_two_accounts_binding_replacement_and_owner_isolation(armed, configure):
    v = armed
    body = ticket()
    await post(v, "orders", body)
    v.client_stub.read.return_value.update(events=[remote_order(status="open", filled="0")])
    await post(v, "sync")
    configure(entry(v.uid, id="desk", uid="222"), entry(v.uid, id="renamed", read_env="FD_FIXTURE_OTHER"))
    v.client_stub.identity.return_value = "222"
    v.client_stub.read.return_value.update(events=[remote_order(), fill()])
    await post(v, "sync")
    page = await read(v, environment="live", q="42")
    assert set(page["accounts"]) == {"desk", "renamed"}
    assert len(page["items"]) == 2
    assert len((await read(v, account="desk"))["items"]) == 1
    linked, = (await read(v, account="renamed"))["items"]
    assert linked["account"] == "desk" and linked["current_account"] == "renamed" and linked["recoverable"]
    link = "/live/" + body["request_id"]
    assert not (await read(v, link))["fees"]
    await read(v, link, 404, await user(v.client))
    await post(v, "orders/" + body["request_id"] + "/refresh", expected=404)
    v.client_stub.fetch.assert_not_awaited()
    configure()
    old = (await read(v, link))["order"]
    assert not old["recoverable"] and old["attention"] == "unbound"
    assert old["account"] == "desk" and old["venue"] == "okx" and old["site"] == "global"
    assert (await read(v, link))["diagnostics"]["next"] == "rebind"


async def test_ambiguous_venue_id_never_charges_two_distinct_intents(armed):
    v = armed
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    await post(v, "orders", ticket())
    await post(v, "orders", ticket(), 409)
    await sync_fills(v, fee="-0.000001", total="0.000999")
    await post(v, "orders", ticket())
    await post(v, "sync")
    assert "fill_mismatch" in (await desk(v))["changes"]
    result = await read(v, view="attention", q="42")
    assert len(result["items"]) == 2
    for item in result["items"]:
        assert item["attention"] == "order_mismatch"
        details = await read(v, "/live/" + item["reference"])
        assert not details["fees"] and Decimal(details["attributed"]) == 0


async def test_same_request_id_separate_environments_stale_binding_and_failed_lookup(armed, remote, monkeypatch):
    v = armed
    enable(monkeypatch, str(v.uid))
    body = intent()
    rid = body["request_id"]
    await call(v, BINANCE, body)
    await post(v, "orders", ticket(request_id=rid))
    two = (await read(v, q=rid))["items"]
    assert {item["origin"] for item in two} == {"live", "demo"}
    assert len(two) == 2
    remote.fetch.side_effect = SandboxError("unavailable")
    for _ in range(2):
        await call(v, BINANCE + "/" + rid + "/refresh", {}, status=503)
    check = await read(v, "/demo/" + rid)
    assert check["order"]["attention"] == "unverified"
    assert sum(e["operation"] == "unverified" for e in check["events"]) == 1
    remote.fetch.side_effect = None
    remote.fetch.return_value = Snapshot("open", "1234", "0")
    await call(v, BINANCE + "/" + rid + "/refresh", {})
    assert not (await read(v, "/demo/" + rid))["order"]["attention"]
    monkeypatch.setenv("FD_SANDBOX_BINANCE_KEY", "replacement")
    item, = (await read(v, q=rid, view="attention"))["items"]
    assert item["origin"] == "demo" and item["attention"] == "unbound" and not item["recoverable"]
    await call(v, BINANCE + "/" + rid + "/refresh", {}, status=409)
    assert remote.fetch.await_count == 3
    assert (await read(v, "/live/" + rid))["order"]["recoverable"]
    v.client_stub.fetch.assert_not_called()
    assert await wallet(v) == v.initial


async def test_history_gap_recovery_and_bad_client_link_stay_read_only(account):
    v = account
    v.client_stub.read.return_value.update(events=[remote_order(status="open", filled="0")])
    await post(v, "sync")
    first, = (await read(v, view="open"))["items"]
    assert not first["recoverable"] and first["origin"] == "imported"
    v.client_stub.read.return_value.update(events=[])
    await post(v, "sync")
    missing, = (await read(v, view="attention"))["items"]
    assert missing["attention"] == "unknown"
    v.client_stub.read.return_value.update(events=[remote_order(), fill()])
    await post(v, "sync")
    details = await read(v, "/imported/" + first["reference"])
    assert details["order"]["status"] == "filled" and not details["order"]["attention"]
    assert [e["operation"] for e in details["events"] if not e.get("fill")] == ["sync", "gap", "sync"]
    v.client_stub.place.assert_not_called()
    v.client_stub.cancel.assert_not_called()


async def test_first_bulk_history_sync_populates_statistics_and_keeps_page_links(account):
    v = account
    v.client_stub.read.return_value.update(events=[
        remote_order(id=str(n), at=1790000000 + n) for n in range(1, 1001)
    ])
    await post(v, "sync")
    async with v.state.db.session_factory() as db:
        stats = await db.scalars(text("""
            SELECT reltuples FROM pg_class WHERE oid IN
              ('exchange_venue_events'::regclass, 'exchange_venue_order_changes'::regclass)
        """))
        assert all(size >= 1000 for size in stats)
    first = await read(v, environment="live", limit=1)
    second = await read(v, environment="live", limit=1, before=first["before"])
    assert [p["items"][0]["venue_order_id"] for p in (first, second)] == ["1000", "999"]


async def test_busy_market_links_each_fill_once_before_keyset_pagination(venue):
    uid = UUID((await read(venue))["owner_id"])
    async with venue.app.state.db.session_factory() as db:
        exchange = Exchange(db, uid, lambda: NOW)
        # Thousands of observations on the same market used to make even
        # a single detail lookup compare all pairs of native IDs.
        await db.execute(text("""
            INSERT INTO exchange_venue_orders
                (owner, request_id, binding, client_id, venue_order_id, fields, notional,
                 status, filled, created_at, busy_until, revision)
            SELECT :owner, gen_random_uuid(), 'isolated', replace(gen_random_uuid()::text, '-', ''), n::text,
                jsonb_build_object('product','spot','symbol','BTCUSDT','side','BUY','price','50000','quantity','1'),
                50000, 'filled', '1', 1780000000 + n, 0, 1
            FROM generate_series(1, 5000) n
        """), {"owner": uid})
        await db.execute(text("""
            INSERT INTO exchange_venue_events (user_id, binding, event_key, at, data)
            SELECT owner, binding, kind || ':spot:BTCUSDT:' || venue_order_id, created_at,
                fields || jsonb_build_object('at', created_at, 'kind', kind, 'status','filled','filled','1',
                    'order_id', venue_order_id, 'id', venue_order_id, 'fee','-0.5','fee_asset','USDT')
            FROM exchange_venue_orders CROSS JOIN (VALUES ('order'), ('fill')) AS kinds(kind) WHERE owner = :owner
        """), {"owner": uid})
        await db.execute(text("""
            INSERT INTO exchange_venue_order_changes
                (owner, origin, reference, venue, site, account, operation, at, status, filled, venue_order_id)
            SELECT owner, 'live', request_id::text, 'okx', 'global', 'bulk', 'submit', created_at,
                status, filled, venue_order_id FROM exchange_venue_orders WHERE owner = :owner
        """), {"owner": uid})
        # Match the restore path. Before ANALYZE the planner estimates just
        # one receipt for an account that has been bulk-loaded from scratch.
        await db.execute(text("ANALYZE exchange_venue_events, exchange_venue_order_changes, exchange_venue_orders"))
        # Use a generous circuit breaker, not a wall-clock performance assertion.
        await db.execute(text("SET LOCAL statement_timeout = '10s'"))
        first = await order_center.page(exchange, Filters())
        second = await order_center.page(exchange, Filters(before=first["before"]))
        rows = first["items"] + second["items"]
        assert [int(r["venue_order_id"]) for r in rows] == list(range(5000, 4940, -1))
        assert all(r["origin"] == "live" and not r["attention"] and r["account"] == "bulk" for r in rows)
        detail = await order_center.detail(exchange, "live", rows[0]["reference"])
        assert detail["order"] == rows[0] and detail["attributed"] == "1"
        assert detail["fees"] == [{"asset": "USDT", "amount": "-0.5"}]
        assert len(detail["events"]) == 2


def test_swap_order_ids_are_only_taken_from_explicit_native_order_id():
    from fd_paper_trading.paper_exchange.venue_client_read import _event

    common = dict(side="buy", billId="7", ts="1700000000000", fillSz="1", fillPx="49999", fee="-1", feeCcy="USDT")
    assert "order_id" not in _event(common, "BTCUSDT", "swap", "fill", False)
    assert _event(dict(common, ordId="19"), "BTCUSDT", "swap", "fill", False)["order_id"] == "19"
    assert "order_id" not in _event(dict(common, ordId="0"), "BTCUSDT", "swap", "fill", False)


async def test_verified_partial_before_opening_covers_only_unitemized_historical_fills(account, monkeypatch):
    from fd_paper_trading.paper_exchange import access
    from test_exchange_venue_accounts import balance

    v = account
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    cutoff = now - 2 * 86400
    order = remote_order(at=cutoff, status="partial", quantity="1", filled="0.4", price="10")
    old = fill(at=cutoff - 10, quantity="0.1", price="10", fee="-0.01")
    data.update(events=[order, old])
    await post(v, "sync")
    row, = (await read(v, environment="live"))["items"]
    path = "/imported/" + row["reference"]
    assert row["attention"] is None
    detail = await read(v, path)
    assert detail["attributed"] == "0.1" and detail["opening_unitemized"] == "0.3"
    assert detail["diagnostics"]["reason"] == "opening_unitemized"
    assert detail["diagnostics"]["next"] == "reconcile"
    assert next(s["state"] for s in detail["diagnostics"]["steps"] if s["stage"] == "fills") == "missing"

    now += 10
    order.update(at=now, filled="0.5")
    data.update(events=[order])
    await post(v, "sync")
    # An order increase after the anchor still needs its own receipt.
    assert "fill_mismatch" in (await desk(v))["changes"]
    assert (await read(v, path))["order"]["attention"] == "fill_mismatch"
    trade = fill(at=now, id="78", quantity="0.1", price="10", fee="0")
    data.update(events=[order, trade, trade], balances=[balance("USDT", "999", "1"), balance("BTC", "0.1", "10")])
    for _ in range(2):
        now += 5
        await post(v, "sync")
        assert (await desk(v))["matched"]
        detail = await read(v, path)
        assert not detail["order"]["attention"] and detail["order"]["filled"] == "0.5"
        assert detail["attributed"] == "0.2" and detail["opening_unitemized"] == "0.3"
        assert detail["fees"] == [dict(asset="USDT", amount="-0.01")]
    # Late historical evidence replaces only the undocumented portion.
    data.update(events=[order, fill(at=cutoff, id="79", quantity="0.3", price="10", fee="-0.02")])
    await post(v, "sync")
    assert (await desk(v))["matched"]
    detail = await read(v, path)
    assert detail["attributed"] == "0.5" and detail.get("opening_unitemized") is None
    assert detail["fees"] == [dict(asset="USDT", amount="-0.03")]
    data.update(events=[order, fill(at=cutoff, id="80", quantity="0.1", price="10", fee="0")])
    await post(v, "sync")
    assert "fill_mismatch" in (await desk(v))["changes"]
    assert (await read(v, path))["order"]["attention"] == "fill_mismatch"


async def test_post_opening_partial_never_seeds_a_synthetic_fill_baseline(account, monkeypatch):
    from fd_paper_trading.paper_exchange import access

    v = account
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    data = v.client_stub.read.return_value
    data.update(events=[remote_order(at=now, status="partial", quantity="1", filled="0.4")])
    for _ in range(2):
        await post(v, "sync")
        now += 10
        assert "fill_mismatch" in (await desk(v))["changes"]
    row, = (await read(v, environment="live"))["items"]
    detail = await read(v, "/imported/" + row["reference"])
    assert row["attention"] == "fill_mismatch"
    assert detail["attributed"] == "0" and detail.get("opening_unitemized") is None


async def test_upgrade_preserves_partial_evidence_before_first_replacement(account, monkeypatch):
    from fd_paper_trading.paper_exchange import access, venue_accounts as service
    from test_exchange_venue_accounts import balance

    v = account
    a, = service.accounts(v.uid)
    now = access.now()
    monkeypatch.setattr(access, "now", lambda: now)
    prior = now - 3 * 86400
    partial = remote_order(at=prior, status="partial", quantity="1", filled="0.4", price="10")
    async with v.state.db.session_factory() as db:
        db.add(service.VenueSnapshot(
            user_id=v.uid, binding=a.binding, synced_at=now - 60, cursor=now - 60, revision=1,
            read_key=a.key_id(), data=dict(complete=True, matched=True, changes=[], positions=[],
                                           balances=[balance("USDT", "1000", "1")]),
        ))
        db.add(service.VenueEvent(user_id=v.uid, binding=a.binding, event_key="order:spot:BTCUSDT:42",
                                  at=prior, data=partial))
        await db.commit()
    completed = dict(partial, status="filled", at=now - 5, filled="1")
    trade = fill(at=now - 5, quantity="0.6", price="10", fee="0")
    v.client_stub.read.return_value.update(
        events=[completed, trade], balances=[balance("USDT", "994", "1"), balance("BTC", "0.6", "10")],
    )
    await post(v, "sync")
    assert (await desk(v))["matched"]
    row, = (await read(v, environment="live"))["items"]
    detail = await read(v, "/imported/" + row["reference"])
    assert row["status"] == "filled" and not row["attention"]
    assert detail["attributed"] == "0.6" and detail["opening_unitemized"] == "0.4"
    assert detail["fees"] == [dict(asset="USDT", amount="0")]


async def test_opening_fill_with_opposite_side_cannot_support_a_partial_order(account):
    from fd_paper_trading.paper_exchange import access

    v = account
    old = access.now() - 120
    order = remote_order(at=old, status="partial", quantity="1", filled="0.4", price="10")
    trade = fill(at=old, side="SELL", quantity="0.4", price="10")
    v.client_stub.read.return_value.update(events=[order, trade])
    for _ in range(2):
        await post(v, "sync")
        assert "fill_mismatch" in (await desk(v))["changes"]
    row, = (await read(v, environment="live"))["items"]
    assert row["attention"] == "fill_mismatch"
