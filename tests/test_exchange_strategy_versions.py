"""Closed-bar replay, independent shadows and external delegation on disposable data."""
import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import (
    access, copying, migrate, strategy_attribution, strategy_decisions, strategy_versions, venue_plans,
)
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import CopyPlan, Entry, Wallet
from fd_paper_trading.paper_exchange.quant_models import Decision, Version, VersionAction
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.tape import SyntheticTape
from fd_paper_trading.paper_exchange.venue_accounts import VenueEvent
from fd_paper_trading.paper_exchange.venue_control import Plan, VenueOrder
from test_exchange_security import login
from test_exchange_strategies import dca
from test_exchange_venue_execution import (
    PASSWORD, SPOT, YES, account, configure, desk, page, post, rehearse, sync_fills,
)
from test_paper_exchange import BASE, command, user, venue, wallet


async def start(v):
    result = await command(v, "/strategies", **dca(quoted_at=v.clock.now))
    return "/strategies/" + result["id"]


async def history(v, path, status=200, auth=None):
    r = await v.client.get(BASE + path + "/versions", headers=auth or v.auth)
    assert r.status_code == status, r.text
    if status == 200:
        assert "no-store" in r.headers["cache-control"]
    return r.json()


async def vcmd(v, path, endpoint, status=200, **params):
    if "review_id" not in params:
        params["review_id"] = (await history(v, path))["review_id"]
    return await command(v, path + "/" + endpoint, status, **params)


async def candidate(v, path, qty=0.002, **options):
    return await vcmd(v, path, "versions", template="dca", params=dict(quantity=qty, interval_bars=1), **options)


async def shadow(v, path, op="shadow", **options):
    return await vcmd(v, path, "shadow", operation=op, version=2, **options)


async def switch(v, path, version=2, operation="promote", **options):
    return await vcmd(v, path, "release", operation=operation, version=version, **(PASSWORD | options))


async def replay(v, path, row, status=200, auth=None):
    r = await v.client.post(BASE + path + "/replay", headers=auth or v.auth,
                            json=dict(release=row["release"], bar_end=row["bar_end"]))
    assert r.status_code == status, r.text
    return r.json()


async def test_shadow_never_writes_wallet_publications_or_orders_and_replay_is_frozen(venue, monkeypatch):
    v = venue
    path = await start(v)
    plan_id = UUID(path.split("/")[-1])
    original = await wallet(v)
    first = await history(v, path)
    assert first["current"] == 1 and len(first["versions"]) == 1 and first["observations"] == []
    rid = str(uuid4())
    saved = await candidate(v, path, request_id=rid, review_id=first["review_id"])
    assert saved["version"] == 2 and not saved["replayed"]
    assert (await candidate(v, path, request_id=rid, review_id=first["review_id"]))["replayed"]
    await candidate(v, path, 0.003, request_id=rid, status=409)
    await candidate(v, path, status=409)
    await shadow(v, path, review_id=first["review_id"], status=409)
    await shadow(v, path)
    current = await history(v, path)
    assert current["shadow"]["version"] == 2 and current["current"] == 1
    [initial] = current["observations"]
    assert initial["shadow"] and not initial["live"] and Decimal(initial["quantity"]) == Decimal("0.002")
    after = await wallet(v)
    assert original["copies"] == after["copies"] and original["sequence"] == after["sequence"]
    v.clock.now += STEP
    await asyncio.gather(*(v.app.state.exchange_sweeper.sweep() for _ in range(2)))
    current = await history(v, path)
    latest, trial, previous = current["observations"]
    assert previous == initial and not latest["shadow"] and trial["shadow"]
    assert latest["bar_end"] == trial["bar_end"] and latest["release"] != trial["release"]
    assert Decimal(latest["quantity"]) == Decimal("0.001") and Decimal(trial["quantity"]) == Decimal("0.002")
    assert Decimal(current["shadow"]["quantity"]) == Decimal("0.004")
    async with v.app.state.db.session_factory() as db:
        owner = (await db.get(CopyPlan, plan_id)).user_id
        fills = list(await db.scalars(select(Entry).where(Entry.user_id == owner, Entry.kind == "COPY_BUY")))
        assert len(fills) == 1 and fills[0].detail["strategy_release"] == latest["release"]
        assert Decimal(fills[0].detail["quantity"]) == Decimal("0.001")
        assert not await db.scalar(select(VenueOrder).where(VenueOrder.owner == owner))
    await shadow(v, path, "stop")
    assert not (await history(v, path))["shadow"]
    other = await user(v.client)
    await history(v, path, 404, other)
    await replay(v, path, trial, 404, other)
    await command(v, path + "/versions", 404, auth=other, template="dca",
                  params=dict(quantity=0.004, interval_bars=1), review_id=current["review_id"])
    monkeypatch.setattr(v.app.state.exchange_tape, "completed", lambda *a: pytest.fail("read mutable tape"))
    for row in (initial, trial, latest):
        result = await replay(v, path, row)
        assert result["matched"] and result["digest"] == row["digest"] and result["bars"] >= 126
    async with v.app.state.db.session_factory.begin() as db:
        event = await db.get(Decision, (plan_id, UUID(trial["release"]), trial["bar_end"]))
        event.inputs = dict(event.inputs, cash="0")
    await replay(v, path, trial, 409)


async def test_closed_bar_waits_for_both_source_and_published_depth(venue, monkeypatch):
    v = venue
    v.clock.now -= v.clock.now % STEP
    path = await start(v)
    await candidate(v, path)
    tape = v.app.state.exchange_tape
    frame = tape.frame
    sweep = v.app.state.exchange_sweeper.sweep

    def preclose(symbol, now):
        f = frame(symbol, now)
        return replace(f, quote=replace(f.quote, ts_event=now - 1))

    with monkeypatch.context() as m:
        m.setattr(tape, "frame", preclose)
        await shadow(v, path, status=409)
    assert (await history(v, path))["shadow"] is None
    await shadow(v, path)
    initial = await history(v, path)
    v.clock.now += STEP
    for stale in (preclose, lambda symbol, now: replace(frame(symbol, now), at=now - 1)):
        with monkeypatch.context() as m:
            m.setattr(tape, "frame", stale)
            await sweep()
        data = await history(v, path)
        assert data["observations"] == initial["observations"] and data["shadow"] == initial["shadow"]
        assert (await wallet(v))["copies"][0]["last_bar"] == v.clock.now - STEP
    await sweep()
    funded, trial, previous = (await history(v, path))["observations"]
    assert previous == initial["observations"][0]
    assert funded["bar_end"] == trial["bar_end"] == v.clock.now
    assert not funded["shadow"] and trial["shadow"]
    assert (await wallet(v))["copies"][0]["last_bar"] == v.clock.now


async def test_stop_retires_shadow_and_preserves_owner_scoped_archived_replay(venue, monkeypatch):
    v = venue
    monkeypatch.setattr(strategy_versions, "ARCHIVE_PAGE", 1)
    url = BASE + "/strategies/archive"
    ids = []
    for _ in range(2):
        path = await start(v)
        pid = path.split("/")[-1]
        ids.append(pid)
        await candidate(v, path)
        await shadow(v, path)
        [decision] = (await history(v, path))["observations"]
        await command(v, "/copies/" + pid, operation="stop")
        stopped = await history(v, path)
        assert stopped["status"] == "STOPPED" and stopped["shadow"] is None
        assert (await replay(v, path, decision))["matched"]
        await candidate(v, path, 0.003, status=409)
        async with v.app.state.db.session_factory.begin() as db:
            plan = await db.get(CopyPlan, UUID(pid))
            assert "shadow" not in plan.spec
            # Stopped records written by old versions may retain a shadow.
            plan.spec = dict(plan.spec, shadow={"legacy": True})
        assert (await history(v, path))["shadow"] is None
    await start(v)  # an active strategy is never part of the archive
    ids.sort(reverse=True)
    params = {}
    for i, pid in enumerate(ids):
        result = await v.client.get(url, headers=v.auth, params=params)
        assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
        assert result.json() == dict(items=[dict(id=pid, symbol="BTCUSDT", template="dca",
                                                 version=1, started_at=v.clock.now)],
                                     before=pid if i == 0 else None)
        params = {"before": pid}
    other = await user(v.client)
    assert (await v.client.get(url, headers=other)).json() == {"items": [], "before": None}
    assert (await v.client.get(url, headers=other, params=params)).status_code == 404
    await history(v, path, 404, other)
    await replay(v, path, decision, 404, other)


async def test_archive_index_upgrades_a_versioned_store_without_touching_history(venue):
    v = venue
    path = await start(v)
    pid = UUID(path.split("/")[-1])
    await command(v, "/copies/" + str(pid), operation="stop")
    db = v.app.state.db
    index = text("SELECT pg_get_indexdef(to_regclass('ix_exchange_strategy_archive'))")
    archived = select(CopyPlan.spec).where(CopyPlan.id == pid, CopyPlan.status == "STOPPED")
    # The deployed revision skips create_all. Rehearse the DDL inside a
    # rollback-only transaction on the disposable PostgreSQL venue.
    async with db.engine.connect() as conn:
        expected = await conn.scalar(index)
        assert "(user_id, started_at, id)" in expected and "STOPPED" in expected and "strategy" in expected
        original = await conn.scalar(archived)
        assert original["template"] == "dca"
        await migrate.migrate(conn, db.exchange_source, "venue_55_risk_quant")
        assert await conn.scalar(index) is None
        assert await conn.scalar(archived) == original
        assert await migrate.migrate(conn, db.exchange_source) == migrate.HEAD
        assert await conn.scalar(index) == expected
        assert await conn.scalar(archived) == original


async def test_protection_retires_shadow_while_exit_waits_for_bids(venue, monkeypatch):
    v = venue
    result = await command(v, "/strategies", **dca(quoted_at=v.clock.now, stop_pct="1"))
    path = "/strategies/" + result["id"]
    await candidate(v, path)
    await shadow(v, path)
    sweep = v.app.state.exchange_sweeper.sweep
    v.clock.now += STEP
    await sweep()
    before = await history(v, path)
    assert before["shadow"] and Decimal(before["observations"][0]["quantity"]) > 0
    tape = v.app.state.exchange_tape
    frame = tape.frame

    def no_bids(symbol, now):
        f = frame(symbol, now)
        return replace(f, mark=Decimal(1), book={**f.book, "bids": []})

    v.clock.now += STEP
    with monkeypatch.context() as m:
        m.setattr(tape, "frame", no_bids)
        await sweep()
    exiting = await history(v, path)
    assert exiting["status"] == "EXITING" and exiting["shadow"] is None
    assert exiting["observations"] == before["observations"]
    async with v.app.state.db.session_factory() as db:
        assert "shadow" not in (await db.get(CopyPlan, UUID(result["id"]))).spec
    v.clock.now += tape.tick
    await sweep()
    stopped = await history(v, path)
    assert stopped["status"] == "STOPPED" and stopped["shadow"] is None


def crossing_bars(start_bar):
    def candles(symbol, end, limit):
        rows = []
        for ts in range(end - STEP * limit, end, STEP):
            px = "49000" if (ts - start_bar) // STEP % 2 else "51000"
            rows.append(dict(time=ts, open=px, high=px, low=px, close=px, volume=10))
        return rows

    return candles


@pytest.mark.parametrize("cross_bar", [False, True])
async def test_pending_shadow_sell_retries_only_on_new_depth_and_keeps_the_original_decision(venue, monkeypatch, cross_bar):
    v = venue
    start_bar = v.clock.now - v.clock.now % STEP
    tape = v.app.state.exchange_tape
    frame = tape.frame
    bids = []

    def limited(symbol, now):
        current = frame(symbol, now)
        return replace(current, book={**current.book, "bids": list(bids)})

    monkeypatch.setattr(tape, "completed", crossing_bars(start_bar))
    spec = dict(template="sma_cross", params=dict(fast=1, slow=2, quantity=0.001))
    started = await command(v, "/strategies", symbol="BTCUSDT", budget="500", quoted_at=v.clock.now, **spec)
    path = "/strategies/" + started["id"]
    await vcmd(v, path, "versions", template=spec["template"], params=dict(spec["params"], quantity=0.002))
    await shadow(v, path)
    sweep = v.app.state.exchange_sweeper.sweep
    v.clock.now += STEP
    await sweep()
    assert Decimal((await history(v, path))["shadow"]["quantity"]) == Decimal("0.002")

    # A sell crossover first sees no bids. Later depth arrives on the same
    # closed candle, including after the funded position is already flat.
    monkeypatch.setattr(tape, "frame", limited)
    v.clock.now += STEP
    await sweep()
    initial = await history(v, path)
    assert initial["observations"][1]["outcome"] == "NO_DEPTH"
    assert Decimal(initial["observations"][1]["signal"]) < 0
    end = initial["observations"][1]["bar_end"]
    for i, (price, left) in enumerate([("49000", "0.0015"), ("49100", "0.001"), ("49200", "0.0005"), ("49300", "0")]):
        bids[:] = [dict(price=price, quantity="0.0005")]
        v.clock.now += STEP if cross_bar and i == 3 else tape.tick
        await asyncio.gather(sweep(), sweep())
        state = await history(v, path)
        assert Decimal(state["shadow"]["quantity"]) == Decimal(left)
        assert state["shadow"]["selling"] == (i < 3)
        paper, trial = [row for row in state["observations"] if row["bar_end"] == end]
        assert trial["digest"] == initial["observations"][1]["digest"]
        assert trial["outcome"] == ("partial" if i < 3 else "filled")
        assert paper["outcome"] == ("partial" if i == 0 else "filled")
        assert Decimal(trial["quantity"]) == Decimal(left) - Decimal("0.002")
        assert len(state["observations"]) == len(initial["observations"]) + int(cross_bar and i == 3)
    assert trial["outcome"] == paper["outcome"] == "filled"
    assert Decimal(trial["price"]) == 49150 and Decimal(paper["price"]) == 49050
    assert Decimal(paper["quantity"]) == Decimal("-0.001")
    assert Decimal(trial["fee"]) > Decimal(paper["fee"]) > 0
    assert (await replay(v, path, trial))["matched"]
    if cross_bar:
        # Once flat, the latest bar is still due. Never consume the same
        # quote for both the previous exit and the next crossover.
        v.clock.now += tape.tick
        await sweep()
        resumed = await history(v, path)
        assert Decimal(resumed["shadow"]["quantity"]) == Decimal("0.002")
        assert resumed["observations"][1]["bar_end"] == end + STEP
    after = await wallet(v)
    assert after["copies"][0]["fills"] == 3 + int(cross_bar) and after["copies"][0]["status"] == "RUNNING"
    async with v.app.state.db.session_factory() as db:
        plan = await db.get(CopyPlan, UUID(started["id"]))
        sells = list(await db.scalars(select(Entry).where(Entry.user_id == plan.user_id, Entry.kind == "COPY_SELL")))
        assert len(sells) == 2
        assert not await db.scalar(select(VenueOrder).where(VenueOrder.owner == plan.user_id))
        # Synthetic historical receipts only, rolled back at the end of this
        # read. Each leg matches its own price and quantity, not the whole exit.
        await check_exit_attribution(db, plan, sells, end)


async def check_exit_attribution(db, plan, sells, end):
    binding, pid = "fixture", uuid4()
    db.add(Plan(owner=plan.user_id, id=pid, source_id=plan.id, epoch=uuid4(), binding=binding,
                symbol=plan.symbol, kind="strategy", status="exited", budget=plan.budget, cursor=0))
    for entry in sells:
        leg = entry.detail
        oid = str(entry.sequence)
        fields = dict(product="spot", symbol=plan.symbol, quantity=leg["quantity"], side="SELL")
        routing = dict(signal_sequence=entry.sequence, source_release=leg["strategy_release"])
        db.add(VenueOrder(owner=plan.user_id, request_id=uuid4(), binding=binding, plan_id=pid, client_id=uuid4().hex,
                          venue_order_id=oid, status="filled", fields=fields, routing=routing, filled=fields["quantity"],
                          created_at=leg["sample"] + 1, notional=Decimal(fields["quantity"]) * Decimal(leg["price"])))
        db.add(VenueEvent(user_id=plan.user_id, binding=binding, event_key=f"fill:spot:{plan.symbol}:{oid}",
                          at=leg["sample"] + 2, data=dict(fields, kind="fill", order_id=oid, price=leg["price"])))
    await db.flush()
    rows = (await strategy_attribution.observations(db, plan))["observations"]
    paper, trial = [row for row in rows if row["bar_end"] == end]
    assert len(paper["live"]) == 2 and not trial["live"]
    for item in paper["live"]:
        assert item["matched"] and item["delay_seconds"] == 1
        assert Decimal(item["quantity_gap"]) == Decimal(item["slippage_bps"]) == 0


async def test_shadow_evaluation_failure_never_suppresses_a_funded_signal(venue, monkeypatch):
    v = venue
    path = await start(v)
    await candidate(v, path)
    await shadow(v, path)
    before = (await history(v, path))["shadow"]
    calculate = strategy_decisions.decide

    async def failing_candidate(*args, **kwargs):
        if kwargs.get("shadow"):
            raise ArithmeticError("trial unavailable")
        return await calculate(*args, **kwargs)

    monkeypatch.setattr(strategy_decisions, "decide", failing_candidate)
    v.clock.now += STEP
    assert (await v.app.state.exchange_sweeper.sweep())[1] == 0
    failed = await history(v, path)
    paper, original = failed["observations"]
    assert not paper["shadow"] and Decimal(paper["quantity"]) == Decimal("0.001")
    assert original["shadow"] and failed["shadow"] == dict(before, missed_at=paper["bar_end"])
    monkeypatch.setattr(strategy_decisions, "decide", calculate)
    v.clock.now += STEP
    assert (await v.app.state.exchange_sweeper.sweep())[1] == 0
    after = await history(v, path)
    assert after["shadow"]["missed_at"] is None and Decimal(after["shadow"]["quantity"]) == Decimal("0.004")
    assert len(after["observations"]) == 4


async def test_candidate_rejects_invalid_code_published_switch_and_stale_parallel_confirmation(venue):
    v = venue
    path = await start(v)
    await vcmd(v, path, "versions", 422, template="dca", params={"quantity": 0.002}, code="x")
    await vcmd(v, path, "versions", 400, template="code", params={"quantity": 0.002})
    await candidate(v, path, 1, status=400)
    await candidate(v, path)
    await switch(v, path, status=403, current_password="wrong")
    await switch(v, path, operation="rollback", status=409)
    await command(v, path + "/publish", alias="test" + uuid4().hex[:6])
    await switch(v, path, status=409)
    await command(v, path + "/unpublish")
    data = await history(v, path)
    result = await asyncio.gather(*(v.client.post(BASE + path + "/release", headers=v.auth, json=dict(
        PASSWORD, operation="promote", review_id=data["review_id"], version=2, request_id=str(uuid4())))
        for _ in range(2)))
    assert sorted(r.status_code for r in result) == [200, 409]
    changed = await history(v, path)
    assert changed["current"] == 2 and changed["release"] != data["release"]
    await switch(v, path, 1, "promote", status=409)
    await switch(v, path, 1, "rollback")
    rolled = await history(v, path)
    assert rolled["current"] == 1 and rolled["release"] not in (data["release"], changed["release"])
    assert all(row["released"] for row in rolled["versions"])
    async with v.app.state.db.session_factory() as db:
        records = list(await db.scalars(select(VersionAction).where(VersionAction.plan_id == UUID(rolled["plan_id"]))))
        assert len(records) == 3 and all("current_password" not in str(r.command) for r in records)


async def grant_source(v, monkeypatch, *, cross=False, copy=False):
    # Same deterministic local candles, with the production source label for
    # exercising the grant check. The exchange transport is an AsyncMock.
    class FixtureTape(SyntheticTape):
        name = "public"

    # Authorization time is advanced separately from paper replay.
    now = v.clock.freeze_access(monkeypatch).now
    tape = FixtureTape()
    monkeypatch.setattr(v.state, "exchange_tape", tape)
    v.clock.now = now - now % tape.tick - STEP
    if cross:
        start_bar = v.clock.now - v.clock.now % STEP
        monkeypatch.setattr(tape, "completed", crossing_bars(start_bar))
        frame = tape.frame

        def fixed(symbol, at):
            f = frame(symbol, at)
            # A fixed, one-tick spread with consistent top-of-book prices.
            # Keep the buy benchmark at 50000 and vary only sell-side size.
            quote = replace(f.quote, bid=Decimal("49999.99"), ask=Decimal("50000"))
            asks = [dict(price="50000", quantity="1")]
            bids = [dict(price="49999.99", quantity="1")]
            return replace(f, mark=quote.ask, quote=quote, book={**f.book, "asks": asks, "bids": bids})

        monkeypatch.setattr(tape, "frame", fixed)
        spec = dict(SPOT, step="0.0005", minimum="0.0005")
        if copy:
            example = copying.example

            async def trades(tape, leader, end):
                if leader != "atlas":
                    return await example(tape, leader, end)
                buy = end == start_bar + STEP
                return dict(template="sma_cross", position="0.02" if buy else "0", delta="0.02" if buy else "-0.02")

            monkeypatch.setattr(copying, "example", trades)
            result = await command(v, "/copies", leader="atlas", budget="500", mirror=False, quoted_at=v.clock.now)
            path = "/copies/" + result["id"]
        else:
            result = await command(v, "/strategies", symbol="BTCUSDT", budget="500", quoted_at=v.clock.now,
                                   template="sma_cross", params=dict(fast=1, slow=2, quantity=0.001))
            path = "/strategies/" + result["id"]
    else:
        spec = dict(SPOT, mark_price=str(tape.frame("BTCUSDT", now).quote.ask))
        path = await start(v)
    v.client_stub.read.return_value["instruments"] = [spec]
    v.client_stub.preflight.side_effect = lambda _: spec
    if not copy:
        await candidate(v, path)
    await rehearse(v)
    await post(v, "sync")
    await post(v, "arm", YES)
    [source] = (await page(v))["sources"]
    grant = dict(YES, source_id=source["id"], request_id=str(uuid4()), budget="150")
    if not copy:
        await post(v, "plans", grant, 409)
        grant["source_release"] = source["source_release"]
    await post(v, "plans", grant)
    return path, grant["request_id"], source["source_release"], now - now % tape.tick


@pytest.mark.parametrize("copy,manual_stop", [(True, False), (False, False), (True, True)],
                         ids=["copy", "strategy", "copy-stopped"])
async def test_existing_grant_waits_for_bids_and_follows_each_partial_sale(account, monkeypatch, copy, manual_stop):
    v = account
    path, _, _, now = await grant_source(v, monkeypatch, cross=True, copy=copy)

    async def source_status():
        async with v.state.db.session_factory() as db:
            return (await db.get(CopyPlan, UUID(path.split("/")[-1]))).status

    paper = v.state.exchange_sweeper.sweep
    v.clock.now = now
    await paper()
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    assert await venue_plans.sweep(v.state) == (1, 0)
    await sync_fills(v)

    tape = v.state.exchange_tape
    frame = tape.frame
    bids = []

    def limited(symbol, at):
        f = frame(symbol, at)
        return replace(f, book={**f.book, "bids": list(bids)})

    monkeypatch.setattr(tape, "frame", limited)
    v.clock.now += STEP
    monkeypatch.setattr(access, "now", lambda: v.clock.now + 1)
    v.auth = await login(v, v.initial["user"]["email"])
    await post(v, "sync")
    # Real worker order: paper may be SELLING without having emitted a
    # ledger entry. The existing grant must survive the quiet interval.
    await paper()
    assert await source_status() == "SELLING"
    assert await venue_plans.sweep(v.state) == (1, 0)
    assert (await desk(v))["plans"][0]["status"] == "active"
    assert v.client_stub.place.await_count == 1

    if manual_stop:
        await command(v, path, operation="stop")
        assert await source_status() == "EXITING"
        assert await venue_plans.sweep(v.state) == (1, 1)
        assert (await desk(v))["plans"][0]["status"] == "paused"
        bids.append(dict(price="49999.99", quantity="0.001"))
        v.clock.now += tape.tick
        await paper()
        assert await source_status() == "STOPPED"
        assert await venue_plans.sweep(v.state) == (1, 0)
        v.client_stub.place.assert_awaited_once()
        return

    bids.append(dict(price="49999.99", quantity="0.0005"))
    for order, status in (("43", "SELLING"), ("44", "RUNNING")):
        v.clock.now += tape.tick
        await paper()
        assert await source_status() == status
        v.client_stub.place.return_value = Snapshot("open", order, "0")
        assert await venue_plans.sweep(v.state) == (1, 0)
        v.client_stub.fetch.return_value = Snapshot("open", order, "0")
        assert (await desk(v))["plans"][0]["status"] == "active"
    assert [(c.args[1]["side"], Decimal(c.args[1]["quantity"])) for c in v.client_stub.place.await_args_list] == [
        ("BUY", Decimal("0.001")), ("SELL", Decimal("0.0005")), ("SELL", Decimal("0.0005")),
    ]


@pytest.mark.parametrize("operation,copy", [("pause", False), ("stop", False), ("selling", False), ("selling", True)])
async def test_queued_buy_requires_running_source_even_with_a_valid_grant(account, monkeypatch, operation, copy):
    v = account
    path, pid, release, now = await grant_source(v, monkeypatch, cross=operation == "selling", copy=copy)
    v.clock.now = now
    await v.state.exchange_sweeper.sweep()
    sid = path.split("/")[-1]
    if operation == "selling":
        # The venue worker hasn't processed the buy when the next paper
        # crossover opens a sell. Preserve both decisions at their true bars.
        tape = v.state.exchange_tape
        frame = tape.frame

        def no_bids(symbol, at):
            f = frame(symbol, at)
            return replace(f, book={**f.book, "bids": []})

        v.clock.now += STEP
        with monkeypatch.context() as m:
            m.setattr(tape, "frame", no_bids)
            await v.state.exchange_sweeper.sweep()
        async with v.state.db.session_factory() as db:
            assert (await db.get(CopyPlan, UUID(sid))).status == "SELLING"
    else:
        await command(v, "/copies/" + sid, operation=operation)
    assert await venue_plans.sweep(v.state) == (1, 1)
    assert (await desk(v))["plans"][0]["status"] == "paused"
    v.client_stub.preflight.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()
    await post(v, f"plans/{pid}/resume", dict(YES, source_release=release), 403)
    if operation == "selling" and not copy:
        v.clock.now += tape.tick
        assert (await v.state.exchange_sweeper.sweep())[1] == 0
        sell, buy = (await history(v, path))["observations"]
        assert sell["side"] == "SELL" and buy["side"] == "BUY"
        assert sell["bar_end"] == buy["bar_end"] + STEP


async def test_inconsistent_exit_cursor_cannot_net_a_sale_against_a_recorded_buy(venue):
    v = venue
    path = await start(v)
    sweep = v.app.state.exchange_sweeper.sweep
    v.clock.now += STEP
    await sweep()
    [buy] = (await history(v, path))["observations"]
    assert buy["side"] == "BUY"
    # Simulate a restored exit whose original sale decision is missing.
    async with v.app.state.db.session_factory.begin() as db:
        plan = await db.get(CopyPlan, UUID(path.split("/")[-1]))
        plan.status, plan.reason = "SELLING", "SIGNAL"
    v.clock.now += v.app.state.exchange_tape.tick
    assert (await sweep())[1] == 0
    current = await history(v, path)
    assert current["status"] == "RUNNING" and current["observations"] == [buy]
    assert Decimal((await wallet(v))["copies"][0]["quantity"]) == 0


async def test_release_wins_inflight_preflight_and_rollback_never_restores_delegation(account, monkeypatch):
    v = account
    path, pid, original, now = await grant_source(v, monkeypatch)
    await shadow(v, path)
    await venue_plans.sweep(v.state)
    v.client_stub.place.assert_not_awaited()
    v.clock.now = now
    await v.state.exchange_sweeper.sweep()
    started, release = asyncio.Event(), asyncio.Event()
    old = v.client_stub.preflight.side_effect

    async def delay(fields):
        started.set()
        await asyncio.wait_for(release.wait(), 20)
        return old(fields)

    v.client_stub.preflight.side_effect = delay
    work = asyncio.create_task(venue_plans.sweep(v.state))
    try:
        await asyncio.wait_for(started.wait(), 20)
        await switch(v, path)
        assert (await desk(v))["plans"][0]["status"] == "paused"
        assert not (await history(v, path))["shadow"]
        resume = f"plans/{pid}/resume"
        await post(v, resume, dict(YES, source_release=original), 409)
        await switch(v, path, 1, "rollback")
        await post(v, resume, dict(YES, source_release=original), 409)
        latest = (await history(v, path))["release"]
        await post(v, resume, dict(YES, source_release=latest))
    finally:
        release.set()
        await work
    v.client_stub.place.assert_not_awaited()
    # The failed preflight belongs to the original grant, not the new one.
    assert (await desk(v))["plans"][0]["status"] == "active"
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.place.assert_not_awaited()


async def test_inconsistent_program_cannot_use_an_approved_release(account, monkeypatch):
    v = account
    path, _, _, now = await grant_source(v, monkeypatch)
    v.clock.now = now
    await v.state.exchange_sweeper.sweep()
    async with v.state.db.session_factory.begin() as db:
        plan = await db.get(CopyPlan, UUID(path.split("/")[-1]))
        plan.spec = dict(plan.spec, params=dict(plan.spec["params"], quantity=0.01))
    assert await venue_plans.sweep(v.state) == (1, 1)
    assert (await desk(v))["plans"][0]["status"] == "paused"
    v.client_stub.preflight.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()


async def test_closed_bar_attribution_requires_scoped_itemized_fill_and_preserves_history(account, monkeypatch):
    v = account
    path, pid, original, now = await grant_source(v, monkeypatch)
    v.clock.now = now
    assert (await v.state.exchange_sweeper.sweep())[1] == 0
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.place.assert_awaited_once()
    await switch(v, path, status=409)
    first = (await history(v, path))["observations"][0]
    [pending] = first["live"]
    assert not pending["matched"] and pending["price"] is None and first["release"] == original
    async with v.state.db.session_factory.begin() as db:
        order = await db.get(VenueOrder, (v.uid, UUID(pending["request_id"])))
        order.status, order.filled = "filled", "0.001"
        for i, (price, qty, binding) in enumerate([("50000", "0.0004", order.binding),
                                                  ("50010", "0.0006", order.binding),
                                                  ("70000", "0.001", "another")]):
            db.add(VenueEvent(user_id=v.uid, binding=binding, event_key=f"fill:spot:BTCUSDT:{i}", at=now,
                              data=dict(product="spot", symbol="BTCUSDT", order_id="42", quantity=qty,
                                        price=price, side="BUY", kind="fill", fee="-0.01", fee_asset="USDT")))
    [result] = (await history(v, path))["observations"][0]["live"]
    assert result["matched"] and Decimal(result["price"]) == 50006
    assert Decimal(result["quantity_gap"]) == 0 and result["fees"] == {"USDT": "-0.02"}
    assert result["slippage_bps"] is not None
    await switch(v, path)
    assert (await history(v, path))["observations"][0]["live"] == [result]
