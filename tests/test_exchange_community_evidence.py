"""Read the actual simulated ledger in the disposable venue."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import copy_attribution, migrate
from fd_paper_trading.paper_exchange.catalogue import DAY
from fd_paper_trading.paper_exchange.leaders import STEP
from fd_paper_trading.paper_exchange.models import CopyPlan, Entry
from fd_paper_trading.paper_exchange.rankings import assessment
from test_exchange_review import report
from test_exchange_security import api_token
from test_exchange_strategies import _alternating_source, publish
from test_paper_exchange import BASE, NOW, command, user, venue, wallet


async def _read(v, path, auth=None, status=200, **params):
    response = await v.client.get(BASE + path, headers=auth or v.auth, params=params)
    assert response.status_code == status, response.text
    if status == 200:
        assert "no-store" in response.headers["cache-control"]
    return response.json()


async def _advance(v, steps=1):
    for _ in range(steps):
        v.clock.now += STEP
        await v.app.state.exchange_sweeper.sweep()


@pytest.mark.parametrize("days,gain,drawdown,grade", [
    (2, 10, 0, None), (3, None, 0, None), (3, 10, None, None),
    (3, 1, 5, "A"), (3, 1, 5.004, "B"), (3, 0, 1, "B"),
    (3, 1, 15, "B"), (3, 1, 15.004, "C"), (3, -0.004, 0, "C"), (3, 0.004, 0, "A"),
])
def test_grade_requires_distinct_sale_days_and_reproducible_thresholds(days, gain, drawdown, grade):
    row = SimpleNamespace(performance={}, sell_days=days, gain=gain, drawdown=drawdown, drawdown_pct=drawdown)
    assert assessment(row)["grade"] == grade


async def test_public_returns_reconcile_by_day_and_only_owner_sees_order_links(venue, monkeypatch):
    v = venue
    viewer = await user(v.client)
    owner, alias, path = await _alternating_source(v, monkeypatch)
    evidence = path.removesuffix("copy") + "evidence"
    empty = await _read(v, evidence, viewer)
    assert empty["daily"] == []
    assert empty["assessment"] == {"sell_days": 0, "grade": None, "drawdown_pct": None}
    await command(v, path, auth=viewer, quoted_at=NOW, budget="100", fixed="15")
    await _advance(v, 2)
    first = await _read(v, evidence, viewer)
    assert first["assessment"]["sell_days"] == 1 and first["assessment"]["grade"] is None
    await _advance(v, 12)

    result = await _read(v, evidence, viewer, days=7)
    listings = await _read(v, "/traders", viewer, days=7)
    listing = next(row for row in listings["items"] if row["alias"] == alias)
    assert result["assessment"] == listing["assessment"]
    assert result["performance"] == listing["performance"]
    assert result["assessment"]["sell_days"] >= 3
    assert result["assessment"]["grade"] in ("A", "B", "C")
    assert result["performance"]["fills"] == 14
    assert result["performance"]["exits"] == 7
    assert all(set(row) == {"day", "fills", "exits", "contribution_pp"} for row in result["daily"])
    assert set(result) == {"listing", "days", "as_of", "performance", "assessment", "daily"}
    assert owner["id"] not in str(result)
    contribution = sum(Decimal(str(row["contribution_pp"] or 0)) for row in result["daily"])
    assert abs(contribution - Decimal(str(result["performance"]["realized_pct"]))) <= Decimal(".006")

    private = await _read(v, evidence, days=7)
    async with v.app.state.db.session_factory() as db:
        fills = (await db.scalars(select(Entry).where(
            Entry.detail["copy_id"].astext == owner["id"], Entry.kind.in_(("COPY_BUY", "COPY_SELL")),
        ).order_by(Entry.sequence))).all()
    assert [seq for row in private["daily"] for seq in row["orders"]] == [e.sequence for e in reversed(fills)]
    newest = private["daily"][0]["orders"][0]
    [order] = (await report(v, "/orders", order_id=f"copy-{newest}"))["items"]
    assert order["source"] == "strategy" and order["entries"][0]["sequence"] == newest
    proceeds = sum(Decimal(e.detail["copy_change"]) for e in fills if e.kind == "COPY_SELL")
    net = sum(Decimal(e.detail["realized_pnl"]) for e in fills if e.kind == "COPY_SELL")
    assert round(100 * net / (proceeds - net), 2) == Decimal(str(result["performance"]["realized_pct"]))
    peak = worst = Decimal(0)
    for entry in fills:
        facts = entry.detail
        equity = Decimal(facts["copy_cash"]) + Decimal(facts["copy_quantity"]) * Decimal(facts["price"])
        peak = max(peak, equity)
        worst = max(worst, 100 * (peak - equity) / peak)
    assert Decimal(str(result["assessment"]["drawdown_pct"])) == round(worst, 2)

    v.clock.now += 7 * DAY
    assert not (await _read(v, evidence, viewer, days=7))["daily"]
    assert (await _read(v, evidence, viewer, days=30))["daily"] == result["daily"]
    await command(v, "/strategies/" + owner["id"] + "/unpublish")
    await _read(v, evidence, viewer, 404)
    new = await command(v, "/strategies/" + owner["id"] + "/publish", alias=alias, share_performance=True)
    assert not (await _read(v, "/traders/" + new["execution"]["publication_id"] + "/evidence", viewer))["daily"]


async def test_missing_cost_or_equity_never_implies_zero_risk_or_partial_profit(venue, monkeypatch):
    v = venue
    viewer = await user(v.client)
    owner, _, path = await _alternating_source(v, monkeypatch)
    evidence = path.removesuffix("copy") + "evidence"
    await _advance(v, 4)
    async with v.app.state.db.session_factory() as db:
        sale = await db.scalar(select(Entry).where(
            Entry.detail["copy_id"].astext == owner["id"], Entry.kind == "COPY_SELL",
        ))
        sale.detail = dict(sale.detail, realized_pnl="unknown", copy_cash="NaN")
        await db.commit()
    result = await _read(v, evidence, viewer)
    assert result["performance"]["realized_pct"] is None and result["performance"]["exits"] == 2
    assert all(row["contribution_pp"] is None for row in result["daily"])
    assert result["assessment"]["grade"] is result["assessment"]["drawdown_pct"] is None


async def test_follower_uses_own_receipts_and_keeps_history_after_withdrawal(venue, monkeypatch):
    v = venue
    viewer = await user(v.client)
    owner, _, path = await _alternating_source(v, monkeypatch)
    await _advance(v)
    follow = await command(v, path, auth=viewer, quoted_at=v.clock.now, budget="100", fixed="15", mirror=True)
    attr = "/copies/" + follow["id"] + "/attribution"
    await _read(v, attr, status=404)
    await _read(v, "/copies/" + owner["id"] + "/attribution", status=404)
    initial = await _read(v, attr, viewer)
    assert initial["comparison"] is None
    [buy] = initial["items"]
    assert buy["reason"] == "MIRROR" and buy["signal_seconds"] is None
    assert buy["side"] == "BUY" and buy["realized"] is None and buy["slippage_bps"] is not None
    assert not (await _read(v, "/copies/archive", viewer))["items"]
    await _advance(v, 2)
    [plan] = (await wallet(v, viewer))["copies"]
    result = await _read(v, attr, viewer)
    exit_fill = result["items"][1]
    assert exit_fill["reason"] == "SIGNAL" and exit_fill["side"] == "SELL"
    [order] = (await report(v, "/orders", auth=viewer, order_id="copy-" + str(exit_fill["sequence"])))["items"]
    assert order["source"] == "trader" and order["entries"][0]["copy_id"] == follow["id"]
    assert order["realized_pnl"] == exit_fill["realized"]
    assert exit_fill["signal_seconds"] == (v.clock.now - STEP) % STEP
    assert sum(Decimal(g["fees"]) for g in result["groups"]) == Decimal(plan["fees"])
    assert sum(Decimal(g["realized"]) for g in result["groups"]) == Decimal(plan["realized_pnl"])
    assert await _read(v, attr, viewer, as_of=initial["as_of"]) == initial
    assert (await _read(v, attr, viewer, before=exit_fill["sequence"]))["items"] == [buy]

    await _advance(v, 2)
    compared = await _read(v, attr, viewer)
    assert compared["comparison"]["matched"] == 4  # mirror is not a same-signal observation
    assert Decimal(compared["comparison"]["mean_lag_seconds"]) == 0
    assert Decimal(compared["comparison"]["mean_gap_bps"]).is_finite()
    await command(v, "/strategies/" + owner["id"] + "/unpublish")
    await _advance(v)
    history = await _read(v, "/copies/archive", viewer)
    assert [p["id"] for p in history["items"]] == [follow["id"]]
    archived = await _read(v, attr, viewer)
    assert archived["items"][0]["reason"] == "SOURCE_ENDED"
    assert archived["comparison"] is None
    await _read(v, "/copies/archive", status=404, before=follow["id"])
    await _read(v, attr, viewer, 422, before=0)
    token = await api_token(v, viewer)
    await _read(v, attr, token, 403)


async def test_evidence_requires_current_performance_consent_and_bounded_window(venue):
    v = venue
    viewer = await user(v.client)
    _, listing, _ = await publish(v)
    evidence = "/traders/" + listing + "/evidence"
    await _read(v, evidence, viewer, 404)
    await _read(v, evidence, viewer, 422, days=8)
    await _read(v, evidence, await api_token(v, viewer), 403)


async def test_copy_comparison_excludes_ambiguous_source_fills_and_pins_private_pages(venue, monkeypatch):
    v = venue
    viewer = await user(v.client)
    owner, _, path = await _alternating_source(v, monkeypatch)
    plan = await command(v, path, auth=viewer, quoted_at=NOW, budget="100", fixed="15")
    attr = "/copies/" + plan["id"] + "/attribution"
    monkeypatch.setattr(copy_attribution, "PAGE", 2)
    await _advance(v, 6)
    first = await _read(v, attr, viewer)
    assert first["comparison"]["matched"] == 6
    assert first["before"] == first["items"][-1]["sequence"]
    await _advance(v)
    next_page = await _read(v, attr, viewer, before=first["before"], as_of=first["as_of"])
    assert next_page["comparison"] == first["comparison"]
    assert next_page["groups"] == first["groups"]
    assert next_page["items"][0]["sequence"] < first["before"]
    async with v.app.state.db.session_factory() as db:
        sales = (await db.scalars(select(Entry).where(
            Entry.detail["copy_id"].astext == owner["id"], Entry.kind == "COPY_SELL",
        ).order_by(Entry.sequence))).all()
        # A single incomplete exit is already incomparable before the next fill.
        sales[0].detail = dict(sales[0].detail, copy_quantity="0.00001")
        await db.commit()
    assert (await _read(v, attr, viewer))["comparison"]["matched"] == 6
    async with v.app.state.db.session_factory() as db:
        sales = (await db.scalars(select(Entry).where(
            Entry.detail["copy_id"].astext == owner["id"], Entry.kind == "COPY_SELL",
        ).order_by(Entry.sequence))).all()
        # Simulate the final slice on the same bar and an incomparable feed.
        sales[1].detail = dict(sales[1].detail, signal_at=sales[0].detail["signal_at"])
        sales[2].detail = dict(sales[2].detail, source="another")
        await db.commit()
    updated = await _read(v, attr, viewer)
    assert updated["comparison"]["matched"] == 4
    assert updated["groups"][0]["fills"] == 7
    async with v.app.state.db.session_factory() as db:
        buys = (await db.scalars(select(Entry).where(
            Entry.detail["copy_id"].astext == plan["id"], Entry.kind == "COPY_BUY",
        ).order_by(Entry.sequence.desc()))).all()
        buys[0].detail = dict(buys[0].detail, signal_at=str(buys[0].detail["signal_at"]))
        buys[1].detail = dict(buys[1].detail, signal_at=buys[1].occurred_at + 1)
        await db.commit()
    invalid = await _read(v, attr, viewer)
    assert invalid["comparison"] is None and invalid["items"][0]["signal_seconds"] is None


async def test_copy_archive_ties_and_index_survive_upgrade(venue, monkeypatch):
    v = venue
    viewer = await user(v.client)
    _, listing, _ = await publish(v)
    ids = []
    for _ in range(2):
        plan = await command(v, f"/traders/{listing}/copy", auth=viewer, quoted_at=NOW, budget="100", fixed="15")
        await command(v, "/copies/" + plan["id"], auth=viewer, operation="stop")
        ids.append(plan["id"])
    monkeypatch.setattr(copy_attribution, "PAGE", 1)
    first = await _read(v, "/copies/archive", viewer)
    assert first["before"] == first["items"][0]["id"] == max(ids)
    second = await _read(v, "/copies/archive", viewer, before=first["before"])
    assert second["before"] is None and second["items"][0]["id"] == min(ids)

    index = text("SELECT pg_get_indexdef(to_regclass('ix_exchange_trader_archive'))")
    history = select(CopyPlan.spec).where(CopyPlan.id == UUID(ids[0]), CopyPlan.status == "STOPPED")
    db = v.app.state.db
    async with db.engine.connect() as conn:
        expected = await conn.scalar(index)
        assert "(user_id, started_at, id)" in expected and "STOPPED" in expected and "trader" in expected
        original = await conn.scalar(history)
        assert original["publication_id"] == listing
        await migrate.migrate(conn, db.exchange_source, "venue_751_feed")
        assert await conn.scalar(index) is None and await conn.scalar(history) == original
        assert await migrate.migrate(conn, db.exchange_source) == migrate.HEAD
        assert await conn.scalar(index) == expected and await conn.scalar(history) == original
