"""Read-only attribution from local paper receipts, including stopped releases."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select

from fd_paper_trading.paper_exchange import strategy_attribution
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import CopyPlan, Entry
from fd_paper_trading.paper_exchange.venue_models import Plan, VenueOrder
from test_exchange_review import report
from test_exchange_strategy_versions import candidate, history, shadow, start, switch
from test_paper_exchange import BASE, command, user, venue, wallet


async def tick(v):
    v.clock.now += STEP
    sweep = v.app.state.exchange_sweeper.sweep
    assert all(not errors for _, errors in await asyncio.gather(sweep(), sweep()))


async def performance(v, url, **params):
    result = await v.client.get(BASE + url, headers=v.auth, params=params)
    assert result.status_code == 200, result.text
    assert "no-store" in result.headers["cache-control"]
    return result.json()


async def test_rollbacks_inherited_basis_and_partial_stops_link_each_fill_once(venue, monkeypatch):
    v = venue
    path = await start(v)
    url = path + "/performance"
    pid = path.split("/")[-1]
    await candidate(v, path)
    await shadow(v, path)
    assert (await performance(v, url))["rows"] == []  # shadows have no ledger fills
    await tick(v)
    await switch(v, path)
    second = (await history(v, path))["release"]
    await tick(v)
    await switch(v, path, 1, "rollback")
    third = (await history(v, path))["release"]
    await tick(v)
    data = await performance(v, url)
    assert [r["release"] for r in data["releases"]] == [third, second, pid]
    assert [r["version"] for r in data["releases"]] == [1, 2, 1]
    assert all(r["verified"] and r["fills"] == 1 and Decimal(r["realized_pnl"]) == 0 for r in data["releases"])
    assert [Decimal(r["quantity"]) for r in data["rows"]] == [Decimal("0.001"), Decimal("0.002"), Decimal("0.001")]
    assert all(r["signal_at"] and r["source"] and r["realized_pnl"] is None for r in data["rows"])
    tape = v.app.state.exchange_tape
    frame = tape.frame
    with monkeypatch.context() as m:
        def small_bid(symbol, now):
            f = frame(symbol, now)
            return replace(f, book={**f.book, "bids": [dict(price="50000", quantity="0.001")]})

        m.setattr(tape, "frame", small_bid)
        await command(v, "/copies/" + pid, operation="stop")
    assert (await history(v, path))["status"] == "EXITING"
    await tick(v)
    assert (await history(v, path))["status"] == "STOPPED"
    before = await wallet(v)
    entries = before["history"]["entries"]
    fills = [e for e in entries if e["kind"] in ("COPY_BUY", "COPY_SELL")]
    data = await performance(v, url)
    assert data["plan_id"] == pid and data["symbol"] == "BTCUSDT"
    assert [r["sequence"] for r in data["rows"]] == [e["sequence"] for e in fills]
    assert [r["fills"] for r in data["releases"]] == [3, 1, 1]
    assert [r["side"] for r in data["rows"]] == ["SELL", "SELL", "BUY", "BUY", "BUY"]
    assert all(r["signal_at"] is None for r in data["rows"][:2])
    assert sum(Decimal(r["fees"]) for r in data["releases"]) == sum(Decimal(e["fee"]) for e in fills)
    realized = Decimal(data["releases"][0]["realized_pnl"])
    assert realized == sum(Decimal(e["realized_pnl"]) for e in fills[:2])
    assert realized == Decimal(next(e["plan_pnl"] for e in entries if e["kind"] == "COPY_STOP"))
    for row in data["rows"]:
        [order] = (await report(v, "/orders", order_id=row["order_id"]))["items"]
        assert order["entries"][0]["sequence"] == row["sequence"]
        assert order["entries"][0]["strategy_release"] == row["release"]
    assert before == await wallet(v)
    assert (await v.client.get(BASE + url)).status_code == 401
    assert (await v.client.get(BASE + url, headers=await user(v.client))).status_code == 404


async def test_page_totals_are_pinned_and_exclude_another_users_same_tick_fills(venue, monkeypatch):
    v = venue
    monkeypatch.setattr(strategy_attribution, "PAGE", 1)
    path = await start(v)
    url = path + "/performance"
    original, v.auth = v.auth, await user(v.client)
    other = await start(v)
    v.auth = original
    await tick(v)
    await tick(v)
    page = await performance(v, url)
    [row] = page["rows"]
    assert row["sequence"] == page["before"] == page["as_of"]
    assert page["releases"][0]["fills"] == 2
    await tick(v)
    after = await performance(v, url, before=page["before"], as_of=page["as_of"])
    assert after["before"] is None and after["as_of"] == page["as_of"]
    assert after["rows"][0]["sequence"] < row["sequence"]
    assert after["releases"] == page["releases"]
    assert (await performance(v, url))["releases"][0]["fills"] == 3
    assert (await v.client.get(BASE + other + "/performance", headers=v.auth)).status_code == 404
    assert (await v.client.get(BASE + url + "?before=0", headers=v.auth)).status_code == 422


async def test_missing_release_and_incomplete_receipts_do_not_borrow_current_evidence(venue):
    v = venue
    path = await start(v)
    pid = path.split("/")[-1]
    await tick(v)
    await tick(v)
    await command(v, "/copies/" + pid, operation="stop")
    owner = UUID((await wallet(v))["user"]["id"])
    async with v.app.state.db.session_factory.begin() as db:
        one, two, sale = await db.scalars(select(Entry).where(
            Entry.user_id == owner, Entry.kind.in_(("COPY_BUY", "COPY_SELL")),
        ).order_by(Entry.sequence))
        one.detail = {k: val for k, val in one.detail.items() if k != "strategy_release"}
        two.detail = dict(two.detail, strategy_release=str(uuid4()))
        two.fee = None
        sale.detail = {k: val for k, val in sale.detail.items() if k != "realized_pnl"}
    data = await performance(v, path + "/performance")
    known, unknown = data["releases"]
    assert known["verified"] and known["release"] == pid and known["realized_pnl"] is None
    assert not unknown["verified"] and unknown["release"] is None and unknown["version"] is None
    assert unknown["fills"] == 2 and unknown["fees"] is None
    assert [r["verified"] for r in data["rows"]] == [True, False, False]


async def test_observations_reject_malformed_routes_and_mismatched_signal_legs(venue):
    v = venue
    path = await start(v)
    await tick(v)
    # Local, uncommitted historical orders only. A bad route must neither
    # hide the valid order nor borrow its signal.
    async with v.app.state.db.session_factory() as db:
        plan = await db.get(CopyPlan, UUID(path.split("/")[-1]))
        entry = await db.scalar(select(Entry).where(Entry.user_id == plan.user_id, Entry.kind == "COPY_BUY"))
        leg = entry.detail
        pid, binding = uuid4(), "fixture"
        db.add(Plan(owner=plan.user_id, id=pid, source_id=plan.id, epoch=uuid4(), binding=binding,
                    symbol=plan.symbol, kind="strategy", status="exited", budget=plan.budget, cursor=0))

        def delegated(seq, side="BUY"):
            request = uuid4()
            fields = dict(product="spot", symbol=plan.symbol, quantity=leg["quantity"], side=side)
            route = dict(signal_sequence=seq, source_release=leg["strategy_release"])
            db.add(VenueOrder(owner=plan.user_id, request_id=request, binding=binding, plan_id=pid,
                              client_id=request.hex, status="canceled", fields=fields, routing=route, filled="0",
                              created_at=leg["sample"] + 1, notional=Decimal(leg["quantity"]) * Decimal(leg["price"])))
            return request

        async def linked():
            await db.flush()
            [row] = (await strategy_attribution.observations(db, plan))["observations"]
            return [r["request_id"] for r in row["live"]]

        valid = delegated(entry.sequence)
        for bad in ("invalid", 2**90, str(entry.sequence), float(entry.sequence), True, None):
            delegated(bad)
        delegated(entry.sequence, "SELL")
        assert await linked() == [valid]
        entry.detail = dict(leg, symbol="ETHUSDT")
        assert await linked() == []
        entry.detail = dict(leg, side="SELL")
        assert await linked() == []
        entry.kind = "COPY_SELL"  # The decision itself was still a buy.
        assert await linked() == []
        entry.detail = leg  # A buy-shaped payload cannot override the ledger kind.
        assert await linked() == []
