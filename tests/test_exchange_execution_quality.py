"""Evidence-backed execution measurements. Exchange adapters here are AsyncMocks."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select

from fd_paper_trading.paper_exchange import execution_quality as metrics, venue_plans
from fd_paper_trading.paper_exchange.connections import SandboxOrder
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import Entry
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_control import VenueOrder
from fd_paper_trading.paper_exchange.venue_native_wire import NativeReport
from test_exchange_connections import BINANCE, VERIFY, call, configure as enable, intent, remote
from test_exchange_native_execution import PAIR, enable_native
from test_exchange_order_center import fill, read, remote_order
from test_exchange_risk import Samples
from test_exchange_strategy_versions import grant_source, history, shadow, start, vcmd
from test_exchange_venue_accounts import configure
from test_exchange_venue_execution import YES, account, armed, post, sync_fills, ticket
from test_paper_exchange import NOW, command, order, submit, user, venue, wallet

EMPTY = {"value": None, "samples": 0}


async def test_arrival_survives_wait_partial_children_and_cancel(venue):
    v = venue
    tape = Samples(v)
    tape.publish(0, 1000)
    await submit(v, order(quantity="4", limit_price="995"))
    [parent] = (await read(v, view="open"))["items"]
    ref = parent["reference"]
    tape.publish(3, 990, depth=1)
    await tape.settle()
    tape.publish(5, 992, depth=2)
    await tape.settle()
    await command(v, f"/orders/{ref}/cancel")
    tape.publish(6, 1200)
    detail = (await read(v, "/paper/" + ref))["quality"]
    assert detail["benchmark"] == "arrival" and Decimal(detail["benchmark_price"]) == 1001
    assert Decimal(detail["average_price"]) == Decimal("992.333333333333")
    assert Decimal(detail["slippage_bps"]) == Decimal("-86.5801")
    assert detail["first_fill_seconds"] == 3 and detail["ack_seconds"] is None
    assert detail["cancel_outcome"] == "canceled" and detail["cancel_seconds"] == 0
    assert Decimal(detail["fill_pct"]) == 75

    await submit(v, order(quantity="1", side="SELL", quoted_at=NOW + 6, limit_price="1250"))
    [stats] = (await read(v, "/quality", symbol="BTCUSDT", environment="paper"))["groups"]
    assert stats["orders"] == 2 and stats["cancel_attempts"] == 1
    assert stats["fill_pct"] == dict(samples=2, value="37.5000")
    assert stats["cancel_pct"] == dict(samples=1, value="100.0000")
    assert stats["cancel_seconds"] == dict(samples=1, value="0.0000")
    assert stats["ack_seconds"] == EMPTY and stats["first_fill_seconds"] == dict(samples=1, value="3.0000")
    assert stats["slippage"] == [dict(benchmark="arrival", bps=dict(samples=1, value=detail["slippage_bps"]))]
    [resting] = (await read(v, "/quality", view="open"))["groups"]
    assert resting["slippage"][0]["bps"] == EMPTY
    assert not (await read(v, "/quality", headers=await user(v.client)))["groups"]
    assert not (await read(v, "/quality", source="copy"))["groups"]
    for params in (dict(before="1.paper.x"), dict(limit=1), dict(window_days=0), dict(window_days=366)):
        await read(v, "/quality", 422, **params)
    await read(v, "/quality", 401, headers={})
    v.clock.now += 86401
    assert not (await read(v, "/quality", window_days=1))["groups"]


async def test_legacy_order_never_substitutes_current_mark_or_limit(venue):
    v = venue
    await submit(v, order(limit_price="99000"))
    [item] = (await read(v))["items"]
    async with v.app.state.db.session_factory() as db:
        e = await db.scalar(select(Entry).where(Entry.trade_id == UUID(item["reference"])))
        e.detail = {k: val for k, val in e.detail.items() if not k.startswith("arrival_")}
        await db.commit()
    detail = (await read(v, "/paper/" + item["reference"]))["quality"]
    assert detail["benchmark"] is detail["benchmark_price"] is detail["slippage_bps"] is None
    assert detail["average_price"] != item["price"] and detail["first_fill_seconds"] == 0
    [stats] = (await read(v, "/quality"))["groups"]
    assert not stats["slippage"]


@pytest.mark.parametrize("outcome", ["canceled", "filled"])
async def test_demo_cancel_wait_and_race_are_distinct(venue, remote, monkeypatch, outcome):
    v = venue
    clock = v.clock.freeze_access(monkeypatch)
    enable(monkeypatch, (await call(v))["owner_id"])
    placed = await call(v, BINANCE, intent())
    ref = placed["request_id"]
    path = BINANCE + "/" + ref
    clock.now += 5
    await call(v, path + "/cancel", VERIFY)
    [waiting] = (await read(v, "/quality", q=ref))["groups"]
    assert waiting["cancel_pending"] == waiting["cancel_attempts"] == 1
    assert waiting["cancel_pct"] == waiting["cancel_seconds"] == EMPTY
    clock.now += 7
    remote.fetch.return_value = Snapshot(outcome, "1234", "0.002" if outcome == "filled" else "0.001")
    await call(v, path + "/refresh", {})
    [group] = (await read(v, "/quality", environment="demo", venue="binance"))["groups"]
    detail = (await read(v, "/demo/" + ref))["quality"]
    assert detail["average_price"] is detail["first_fill_seconds"] is None
    assert group["ack_seconds"] == dict(samples=1, value="0.0000")
    assert group["cancel_pending"] == 0 and group["cancel_attempts"] == 1
    if outcome == "filled":
        assert detail["cancel_outcome"] == "lost" and group["cancel_lost"] == 1
        assert group["cancel_pct"] == dict(samples=1, value="0.0000") and group["cancel_seconds"] == EMPTY
    else:
        assert detail["cancel_outcome"] == "canceled" and group["cancel_lost"] == 0
        assert group["cancel_pct"] == dict(samples=1, value="100.0000")
        assert group["cancel_seconds"] == dict(samples=1, value="7.0000")
    remote.cancel.assert_awaited_once()
    remote.fetch.assert_awaited_once()


async def test_live_unmatched_then_two_markets_and_repeated_imports(armed):
    v = armed
    body = ticket()
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    await post(v, "orders", body)
    [missing] = (await read(v, "/quality", environment="live"))["groups"]
    assert missing["fill_pct"] == EMPTY and missing["first_fill_seconds"] == EMPTY
    v.client_stub.read.return_value.update(events=[
        remote_order(), fill(quantity="0.0004", price="49000"), fill(id="78", quantity="0.0006"),
        remote_order(product="swap", quantity="1", filled="1"), fill(product="swap", quantity="1", price="52000"),
    ])
    for _ in range(2):
        await post(v, "sync")
    before = v.client_stub.read.await_count
    groups = (await read(v, "/quality", environment="live", q="42"))["groups"]
    assert [(r["origin"], r["orders"]) for r in groups] == [("imported", 1), ("live", 1)]
    assert all(not g["slippage"] and g["fill_pct"] == dict(samples=1, value="100.0000") for g in groups)
    assert groups[0]["ack_seconds"] == groups[0]["first_fill_seconds"] == EMPTY
    live = (await read(v, "/live/" + body["request_id"]))["quality"]
    assert Decimal(live["average_price"]) == 49600 and live["slippage_bps"] is None
    assert v.client_stub.read.await_count == before


@pytest.mark.parametrize("qty,comparable", [(0.001, True), (0.002, False)])
async def test_only_identical_shadow_signal_is_comparable(venue, qty, comparable):
    v = venue
    path = await start(v)
    await vcmd(v, path, "versions", template="dca", params=dict(quantity=qty, interval_bars=2))
    await shadow(v, path)
    v.clock.now += STEP
    if (v.clock.now // STEP) % 2:
        v.clock.now += STEP
    await v.app.state.exchange_sweeper.sweep()
    paper, trial, initial = (await history(v, path))["observations"]
    assert paper["quality"]["signal_seconds"] == paper["sample"] - paper["bar_end"]
    assert initial["quality"]["shadow_gap_bps"] is None
    if comparable:
        assert Decimal(trial["quality"]["shadow_gap_bps"]) == Decimal(trial["quality"]["shadow_quantity_gap"]) == 0
    else:
        assert trial["quality"]["shadow_gap_bps"] is trial["quality"]["shadow_quantity_gap"] is None
    [group] = (await read(v, "/quality", source="strategy"))["groups"]
    assert group["origin"] == "paper" and group["orders"] == 1
    assert group["slippage"] == [dict(benchmark="signal_close", bps=dict(value=paper["slippage_bps"], samples=1))]


async def test_strategy_delegation_uses_exact_signal_entry(account, monkeypatch):
    v = account
    path, _, _, now = await grant_source(v, monkeypatch, cross=True)
    v.clock.now = now
    await v.state.exchange_sweeper.sweep()
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    assert await venue_plans.sweep(v.state) == (1, 0)
    await sync_fills(v)
    [decision] = (await history(v, path))["observations"]
    [delegated] = decision["live"]
    [item] = (await read(v, environment="live"))["items"]
    detail = (await read(v, "/live/" + item["reference"]))["quality"]
    assert detail["benchmark"] == "paper_fill"
    assert Decimal(detail["benchmark_price"]) == Decimal(decision["price"])
    assert detail["signal_seconds"] == delegated["delay_seconds"]
    assert detail["slippage_bps"] == delegated["slippage_bps"]
    [group] = (await read(v, "/quality", environment="live"))["groups"]
    assert group["slippage"] == [dict(benchmark="paper_fill", bps=dict(value=detail["slippage_bps"], samples=1))]
    # The strategy comparison must not accept a formerly itemized but now
    # unconfirmed order, even on a legacy wallet missing the sample clock.
    async with v.app.state.db.session_factory() as db:
        order_row = await db.get(VenueOrder, (v.uid, UUID(item["reference"])))
        order_row.status = "unknown"
        entry = await db.get(Entry, (v.uid, order_row.routing["signal_sequence"]))
        entry.detail = {k: val for k, val in entry.detail.items() if k != "sample"}
        await db.commit()
    [pending] = (await history(v, path))["observations"][0]["live"]
    assert not pending["matched"] and pending["delay_seconds"] is pending["slippage_bps"] is None
    detail = (await read(v, "/live/" + item["reference"]))["quality"]
    assert detail["signal_seconds"] is detail["slippage_bps"] is detail["fill_pct"] is None


async def test_verified_untriggered_native_group_has_no_fill_bearing_id(account, configure):
    v = account
    await enable_native(v, configure, "okx")
    body = ticket(side="SELL", price="50950", native=PAIR)
    path = "orders/" + body["request_id"]
    v.client_stub.place.return_value = NativeReport(group_id="15", state="open")
    await post(v, "orders", body)
    v.client_stub.manage_native.return_value = NativeReport(group_id="15", state="canceled")
    await post(v, path + "/cancel", dict(current_password=YES["current_password"]))
    detail = (await read(v, "/live/" + body["request_id"]))["quality"]
    assert detail["ack_seconds"] is not None and detail["cancel_outcome"] == "canceled"
    assert detail["cancel_seconds"] is not None and detail["first_fill_seconds"] is None


def test_refused_dispatch_cannot_start_a_later_cancellation_clock():
    row = SimpleNamespace(venue_order_id="1", status="canceled", attention=None, conflict=False,
                          fill_conflict=False, opening_unitemized=None, side="SELL", quantity="1", filled="0",
                          product="spot")
    changes = [dict(at=1, operation="cancel_intent"), dict(at=2, operation="not_sent")]
    final = dict(at=15, operation="fetch", status="canceled", venue_order_id="1")
    assert metrics.remote(row, [*changes, final], [])["cancel_outcome"] is None
    retry = [*changes, dict(at=10, operation="cancel_intent"), final]
    assert metrics.remote(row, retry, [])["cancel_seconds"] == 5


async def test_bounded_sample_filters_before_limit_without_per_order_queries(venue):
    v = venue
    uid = UUID((await wallet(v))["user"]["id"])
    async with v.app.state.db.session_factory() as db:
        engine = db.bind.sync_engine
        for i in range(201):
            db.add(SandboxOrder(user_id=uid, request_id=uuid4(), venue="okx", binding="mock",
                                client_id=uuid4().hex, venue_order_id=str(i), created_at=NOW - i,
                                updated_at=NOW - i, symbol="ETHUSDT" if i == 200 else "BTCUSDT",
                                side="BUY", quantity="1", price="100", filled="0", status="canceled"))
        await db.commit()
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        single = await read(v, "/quality", symbol="ETHUSDT")
        budget = len(statements)
        statements.clear()
        all_rows = await read(v, "/quality")
        assert 0 < len(statements) <= budget
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert not single["truncated"] and single["groups"][0]["orders"] == 1
    assert all_rows["truncated"] and all_rows["groups"][0]["orders"] == all_rows["limit"] == 200
    # No local intent, even though every remote order is canceled.
    assert all_rows["groups"][0]["cancel_pct"] == EMPTY


def test_direction_clock_and_verified_quantity():
    assert metrics.slippage("99", "100", "SHORT") == metrics.slippage("101", "100", "BUY") == "100.0000"
    assert metrics.slippage("1", "0", "BUY") is metrics.elapsed(4, 3) is None
    fills = [dict(side="SELL", price="90", quantity="2", quote="179.99")]
    assert metrics.verified_fills(fills, "SELL", "2", "2")[0] == Decimal("89.995")
    assert metrics.verified_fills(fills, "SELL", "2", "2", "swap")[0] == 90
    for side, qty, filled in [("BUY", "2", "2"), ("SELL", "2", None), ("SELL", "1", "2"), ("SELL", "2", "1")]:
        assert metrics.verified_fills(fills, side, qty, filled) is None
