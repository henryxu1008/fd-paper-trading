"""PostgreSQL reservations across independent simulated clients. Never contacts a venue."""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import access, migrate, venue_orders, venue_plans, venue_risk
from fd_paper_trading.paper_exchange.quant_models import PortfolioPolicy
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_config import Account
from fd_paper_trading.paper_exchange.venue_control import VenueOrder
from test_exchange_venue_accounts import balance, configure, entry, event, snapshot
from test_exchange_venue_execution import (
    PASSWORD, PATH, SPOT, YES, account, authorize_plan, desk, funded_source, page, post, rehearse, signal, ticket, user, venue,
)


def limits(**kwargs):
    return dict(max_gross="10000", max_pending="150", max_orders=8, max_daily="150",
                max_auto="100", max_drawdown_pct="10") | kwargs


async def settings(v, body=None, status=200, *, auth=None, **changes):
    params = dict(PASSWORD, review_id=(await page(v))["risk"]["review_id"],
                  **(dict(action="configure", limits=body) if body else dict(action="reset"))) | changes
    result = await v.client.post(PATH + "/risk", headers=auth or v.auth, json=params)
    assert result.status_code == status, result.text
    return params


async def prepare(v, **values):
    await rehearse(v)
    await post(v, "sync")
    await settings(v, limits(**values))
    await post(v, "arm", YES)


async def secondary(v, action, body=None):
    payload = {}
    if body:
        row = (await page(v))["accounts"][1]
        payload = dict(body, review_id=row["review_id"], confirmation="LIVE second")
    return await v.client.post(PATH + "/second/" + action, headers=v.auth, json=payload)


async def two(v, configure, monkeypatch, *, arm_second=True, **values):
    client = AsyncMock()
    client.identity.return_value = "987654321"
    client.read.return_value = snapshot(balances=[balance("USDT", "500", "1")],
                                        positions=[], instruments=[SPOT], events=[])
    client.preflight.return_value = SPOT
    client.place.return_value = Snapshot("open", "43", "0")
    monkeypatch.setattr(Account, "client", lambda a, write=False: v.client_stub if a.id == "desk" else client)
    for suffix in ("KEY", "SECRET", "PASSPHRASE"):
        monkeypatch.setenv("FD_FIXTURE_OTHER_WRITE_" + suffix, "dummy-secondary-" + suffix)
    configure(entry(v.uid, id="desk", max_order="100", max_daily="150", write_env="FD_FIXTURE_WRITER",
                    allow_auto=True, allow_swap=True),
              entry(v.uid, id="second", uid="987654321", max_order="100", max_daily="150",
                    read_env="FD_FIXTURE_OTHER", write_env="FD_FIXTURE_OTHER_WRITE", allow_auto=True))
    assert (await secondary(v, "sync")).status_code == 200
    await prepare(v, **values)
    if arm_second:
        assert (await secondary(v, "arm", YES)).status_code == 200
    return client


@pytest.mark.exchange_replay
async def test_identical_last_slot_competes_under_one_owner_lock_across_bindings(account, configure, monkeypatch):
    v = account
    client = await two(v, configure, monkeypatch, max_pending="75", max_orders=1)
    proof = (await desk(v))["review_id"]
    v.client_stub.preflight.side_effect = None
    # Both requests must pass the remote read before either can reserve.
    barrier = asyncio.Barrier(2)

    async def preflight(fields):
        await asyncio.wait_for(barrier.wait(), 20)
        return SPOT

    # The first reservation is durable but unconfirmed while the losing
    # request is reviewed. Keep this ordering independent of process load.
    release = asyncio.Event()

    async def acknowledge(*args):
        await asyncio.wait_for(release.wait(), 20)
        return Snapshot("open", "42", "0")

    async def attempt(request):
        try:
            return await request
        finally:
            release.set()

    client.place.side_effect = v.client_stub.place.side_effect = acknowledge
    client.preflight.side_effect = v.client_stub.preflight.side_effect = preflight
    first, second = await asyncio.gather(
        attempt(v.client.post(PATH + "/desk/orders", headers=v.auth, json=ticket(review_id=proof))),
        attempt(secondary(v, "orders", ticket())),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
    failure = next(r for r in (first, second) if r.status_code == 409).json()["error"]
    assert failure["code"] == "venue_risk"
    caps = [dict(field="risk", code="order_count"), dict(field="risk", code="pending")]
    assert failure["fields"] == [*caps, dict(field="risk", code="uncertain")]
    # An acknowledged order still consumes the same capacity, but has
    # stopped being a source of uncertainty.
    v.client_stub.preflight.side_effect = None
    v.client_stub.preflight.return_value = SPOT
    refused = await post(v, "orders", ticket(), 409)
    assert refused["error"]["fields"] == caps
    assert client.place.await_count + v.client_stub.place.await_count == 1
    risk = (await page(v))["risk"]
    assert risk["accounts"] == 2 and Decimal(risk["equity"]) == 1500
    assert risk["orders"] == 1 and Decimal(risk["pending"]) == Decimal(risk["daily"]) == 50
    assert Decimal(risk["manual_room"]) == 0
    async with v.state.db.session_factory() as db:
        assert len(list(await db.scalars(select(VenueOrder).where(VenueOrder.owner == v.uid)))) == 1


async def test_portfolio_unpriced_or_stale_sibling_blocks_new_risk_not_cancel(account, configure, monkeypatch):
    v = account
    client = await two(v, configure, monkeypatch)
    order = ticket()
    await post(v, "orders", order)
    client.read.side_effect = VenueError("unavailable")
    assert (await secondary(v, "sync")).status_code == 503
    assert "stale" in (await page(v))["risk"]["reasons"]
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_awaited_once()
    await post(v, f"orders/{order['request_id']}/cancel", PASSWORD)
    v.client_stub.cancel.assert_awaited_once()
    await post(v, f"orders/{order['request_id']}/refresh")
    client.read.side_effect = None
    client.read.return_value["balances"][0]["price"] = None
    assert (await secondary(v, "sync")).status_code == 200
    assert "unpriced" in (await page(v))["risk"]["reasons"]
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_awaited_once()


async def test_gross_drawdown_persists_recovery_and_explicit_reset_revokes_grants(account):
    v = account
    balances = v.client_stub.read.return_value["balances"]
    balances.append(balance("BTC", "0.01", "50000"))
    await prepare(v, max_gross="549")
    assert Decimal((await page(v))["risk"]["peak"]) == 1500
    await post(v, "orders", ticket(), 409)
    balances[-1]["price"] = "70000"
    await post(v, "sync")
    balances[-1]["price"] = "50000"
    await post(v, "sync")
    risk = (await page(v))["risk"]
    assert risk["circuit"] == "drawdown" and Decimal(risk["peak"]) == 1700
    assert Decimal(risk["drawdown_pct"]) > 11
    await settings(v, limits(), 409)
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_not_awaited()
    balances[-1]["price"] = "71000"
    await post(v, "sync")
    assert (await page(v))["risk"]["circuit"] == "drawdown"
    await settings(v, status=409, review_id=risk["review_id"])
    await settings(v)
    assert not (await page(v))["risk"]["circuit"]
    assert not (await desk(v))["armed"]
    await post(v, "orders", ticket(), 403)


async def test_margin_block_preserves_peak_and_latches_drawdown_until_owner_review(account):
    v = account
    data = v.client_stub.read.return_value
    data["positions"] = [dict(snapshot()["positions"][0], margin_mode="cross", notional="50", mark_price="50000")]
    btc = balance("BTC", "0.01", "50000")
    data["balances"].append(btc)
    await prepare(v)
    data["positions"][0]["margin_ratio"] = "1.1"
    btc["price"] = "70000"
    await post(v, "sync")
    risk = (await page(v))["risk"]
    assert risk["equity_ready"] and risk["reasons"] == ["margin"] and Decimal(risk["peak"]) == 1700
    btc["price"] = "50000"
    await post(v, "sync")
    risk = (await page(v))["risk"]
    assert {"margin", "drawdown", "circuit"} <= set(risk["reasons"])
    assert risk["circuit"] == "drawdown" and Decimal(risk["equity"]) == 1500
    await settings(v, status=409)
    data["positions"][0]["margin_ratio"] = "1.5"
    btc["price"] = "70000"
    await post(v, "sync")
    risk = (await page(v))["risk"]
    assert risk["reasons"] == ["circuit"] and risk["circuit"] == "drawdown"
    assert Decimal(risk["manual_room"]) == 0
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_not_awaited()
    await settings(v)
    assert not (await page(v))["risk"]["circuit"]
    assert not (await desk(v))["armed"]


@pytest.mark.parametrize("issue", ["stale", "unpriced"])
async def test_incomplete_portfolio_valuation_cannot_move_peak_or_latch_drawdown(account, configure, monkeypatch, issue):
    v = account
    btc = balance("BTC", "0.01", "50000")
    v.client_stub.read.return_value["balances"].append(btc)
    other = await two(v, configure, monkeypatch)
    assert Decimal((await page(v))["risk"]["peak"]) == 2000
    if issue == "stale":
        later = access.now() + 121
        monkeypatch.setattr(access, "now", lambda: later)
    else:
        other.read.return_value["balances"][0]["price"] = None
        assert (await secondary(v, "sync")).status_code == 200
    for price in ("120000", "20000", "50000"):
        btc["price"] = price
        await post(v, "sync")
        risk = (await page(v))["risk"]
        assert not risk["equity_ready"] and issue in risk["reasons"] and "drawdown" not in risk["reasons"]
        assert not risk["circuit"] and Decimal(risk["peak"]) == 2000 and Decimal(risk["manual_room"]) == 0
    other.read.return_value["balances"][0]["price"] = "1"
    assert (await secondary(v, "sync")).status_code == 200
    risk = (await page(v))["risk"]
    assert risk["equity_ready"] and not risk["reasons"] and Decimal(risk["peak"]) == 2000


async def test_effective_limits_follow_account_capacity_without_overwriting_policy(account, configure):
    v = account
    risk = (await page(v))["risk"]
    assert risk["limits"] is None
    assert risk["effective_limits"] == dict(max_daily="150", max_auto="150", max_pending="150")
    await prepare(v, max_pending="125")
    await post(v, "orders", ticket())
    for cap, expected in [("50", ("50", "50")), ("200", ("150", "100"))]:
        configure(entry(v.uid, id="desk", max_order="50", max_daily=cap, max_leverage=3,
                        write_env="FD_FIXTURE_WRITER", allow_auto=True, allow_swap=True))
        risk = (await page(v))["risk"]
        assert risk["limits"] == limits(max_pending="125") and Decimal(risk["daily"]) == 50
        assert risk["effective_limits"] == dict(max_daily=expected[0], max_auto=expected[1], max_pending="125")
        if cap == "50":
            assert Decimal(risk["manual_room"]) == 0
            await post(v, "arm", YES)
            await post(v, "orders", ticket(), 409)
            v.client_stub.place.assert_awaited_once()
        else:
            assert Decimal(risk["manual_room"]) == 75


async def test_verified_history_progress_is_not_a_fault_or_a_fresh_balance(account, monkeypatch):
    v = account
    now, day = access.now(), 86400
    monkeypatch.setattr(access, "now", lambda: now)
    await prepare(v)
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text("UPDATE exchange_venue_snapshots SET cursor=:start WHERE user_id=:uid"),
                         dict(uid=v.uid, start=now - 24 * day))
    v.client_stub.read.side_effect = VenueError("unavailable")
    await post(v, "sync", expected=503)
    assert (await page(v))["risk"]["failures"] == 1
    starts = []

    def read(since, **kwargs):
        starts.append(since)
        data = dict(v.client_stub.read.return_value)
        if since + 7 * day < now:
            data.update(history_through=since + 7 * day - 1, complete=False,
                        balances=[balance("USDT", "100", "1")])
        return data

    v.client_stub.read.side_effect = read
    for i in range(4):
        await post(v, "sync")
        state = await page(v)
        risk, row = state["risk"], state["accounts"][0]
        assert risk["failures"] == 0 and not risk["circuit"]
        assert Decimal(risk["peak"]) == 1000
        if i < 3:
            assert row["catching_up"] and row["changes"] == ["incomplete"]
            assert not row["matched"] and not row["writable"] and not risk["equity_ready"]
            await post(v, "orders", ticket(), 409)
    assert starts == [now - 24 * day - 60 + i * (7 * day - 61) for i in range(4)]
    assert not row.get("catching_up") and row["matched"] and row["writable"]
    await post(v, "orders", ticket())
    v.client_stub.place.assert_awaited_once()


@pytest.mark.parametrize("stalled", [True, False])
async def test_incomplete_without_proven_progress_still_trips_the_breaker(account, stalled):
    v = account
    await prepare(v)

    def read(since, **kwargs):
        data = dict(v.client_stub.read.return_value, complete=False)
        if stalled:
            data["history_through"] = since + 60  # merely repeats the overlap
        return data

    v.client_stub.read.side_effect = read
    for i in range(3):
        await post(v, "sync", expected=503 if stalled else 200)
        state = await page(v)
        assert not state["accounts"][0].get("catching_up")
        assert state["risk"]["failures"] == i + 1
    assert state["risk"]["circuit"] == "sync_faults"
    v.client_stub.place.assert_not_awaited()


async def test_repeated_sync_fault_latches_but_reduce_only_is_still_allowed(account):
    v = account
    v.client_stub.read.return_value["positions"] = [
        dict(snapshot()["positions"][0], margin_mode="cross", notional="50", mark_price="50000")]
    await prepare(v)
    assert Decimal((await page(v))["risk"]["swaps"]) == 50
    v.client_stub.read.side_effect = VenueError("unavailable")
    for _ in range(3):
        await post(v, "sync", expected=503)
    assert (await page(v))["risk"]["circuit"] == "sync_faults"
    await settings(v, status=409)
    await post(v, "orders", ticket(), 409)
    swap = ticket(product="swap", leverage="2", margin_mode="cross", reduce_only=True, side="SELL", quantity="1")
    await post(v, "orders", dict(swap, side="BUY"), 409)
    await post(v, "orders", swap)
    v.client_stub.place.assert_awaited_once()
    assert v.client_stub.place.await_args.args[1]["reduce_only"] is True
    v.client_stub.read.side_effect = None
    await post(v, "sync")
    await post(v, "orders", ticket(), 409)
    assert (await page(v))["risk"]["circuit"] == "sync_faults"


async def test_order_import_dedup_partial_reservation_and_unknown_circuit(account):
    v = account
    await prepare(v, max_pending="70")
    order = ticket()
    await post(v, "orders", order)
    raw = v.client_stub.read.return_value
    observed = event("order", id="42", product="spot", quantity="0.001", price="50000",
                     status="open", filled="0", at=access.now())
    raw["events"] = [observed, dict(observed, id="90", quantity="0.0004")]
    await post(v, "sync")
    risk = (await page(v))["risk"]
    assert not risk["reasons"] and Decimal(risk["pending"]) == 70 and risk["orders"] == 2
    await post(v, "orders", ticket(), 409)
    v.client_stub.fetch.side_effect = VenueError("unavailable")
    await post(v, f"orders/{order['request_id']}/refresh", expected=409)
    assert (await page(v))["risk"]["circuit"] == "uncertain"
    await settings(v, status=409)
    v.client_stub.place.assert_awaited_once()


async def test_policy_password_binding_decimal_validation_and_isolation(account):
    v = account
    await rehearse(v)
    await post(v, "sync")
    await settings(v, limits(), 403, current_password="wrong")
    for invalid in (dict(max_orders=True), dict(max_auto="151"), dict(max_gross="0"), dict(max_drawdown_pct="101")):
        await settings(v, limits(**invalid), 422)
    await settings(v, limits(), 409, auth=await user(v.client))
    submitted = await settings(v, limits())
    await settings(v, limits(), 409, review_id=submitted["review_id"])
    await post(v, "arm", YES)
    prior = (await desk(v))["review_id"]
    await settings(v, limits(max_orders=3))
    assert not (await desk(v))["armed"]
    await post(v, "arm", dict(YES, review_id=prior), 409)
    async with v.state.db.session_factory() as db:
        policy = await db.get(PortfolioPolicy, v.uid)
        assert policy.limits["max_orders"] == 3
    export = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert "max_gross" not in export.text and "max_auto" not in export.text


async def test_new_reservations_invalidate_an_open_portfolio_confirmation(account):
    v = account
    await prepare(v)
    before_grant = (await page(v))["risk"]["review_id"]
    await authorize_plan(v)
    await settings(v, limits(), 409, review_id=before_grant)
    before_order = (await page(v))["risk"]["review_id"]
    await post(v, "orders", ticket())
    await settings(v, limits(), 409, review_id=before_order)
    # Failed policy edits cannot revoke a concurrently approved grant.
    row = await desk(v)
    assert row["armed"] and row["plans"][0]["status"] == "active"


async def test_manual_spend_cannot_consume_another_grant_and_pause_returns_unused_room(account):
    v = account
    await prepare(v)
    _, path = await authorize_plan(v)
    assert Decimal((await page(v))["risk"]["manual_room"]) == 50
    await post(v, "orders", ticket(quantity="0.002"), 409)
    v.client_stub.place.assert_not_awaited()
    await post(v, path + "pause", PASSWORD)
    await post(v, "orders", ticket(quantity="0.002"))
    assert Decimal((await page(v))["risk"]["manual_room"]) == 50
    await post(v, path + "resume", YES, 409)
    assert (await desk(v))["plans"][0]["status"] == "paused"


async def test_cross_account_grant_competition_enforces_the_auto_pool(account, configure, monkeypatch):
    v = account
    await two(v, configure, monkeypatch, max_daily="300", max_auto="100")
    source, path = await authorize_plan(v)
    await post(v, path + "pause", PASSWORD)
    proof = (await desk(v))["review_id"]
    grant = dict(YES, source_id=str(source), request_id=str(uuid4()), budget="100")
    a, b = await asyncio.gather(
        v.client.post(PATH + "/desk/" + path + "resume", headers=v.auth, json=dict(YES, review_id=proof)),
        secondary(v, "plans", grant),
    )
    assert sorted((a.status_code, b.status_code)) == [200, 409], (a.text, b.text)
    risk = (await page(v))["risk"]
    assert Decimal(risk["allocated"]) == 100 and Decimal(risk["auto"]) == 0
    v.client_stub.place.assert_not_awaited()


async def test_lower_drawdown_limit_latches_without_waiting_for_next_sync(account):
    v = account
    balances = v.client_stub.read.return_value["balances"]
    balances.append(balance("BTC", "0.02", "50000"))
    await prepare(v, max_drawdown_pct="20")
    balances[-1]["price"] = "40000"
    await post(v, "sync")
    risk = (await page(v))["risk"]
    assert not risk["reasons"] and not risk["circuit"] and Decimal(risk["drawdown_pct"]) == 10
    await settings(v, limits(max_drawdown_pct="10"))
    assert (await page(v))["risk"]["circuit"] == "drawdown"
    balances[-1]["price"] = "50000"
    await post(v, "sync")
    assert (await page(v))["risk"]["circuit"] == "drawdown"


async def test_previous_day_intent_is_not_dispatched_under_todays_allowance(account, monkeypatch):
    v = account
    await prepare(v)
    transmit = venue_orders.transmit

    async def rollover(db, state, a, order, *args, **kwargs):
        order.created_at -= 86400
        return await transmit(db, state, a, order, *args, **kwargs)

    monkeypatch.setattr(venue_orders, "transmit", rollover)
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_not_awaited()
    assert (await desk(v))["orders"][0]["status"] == "rejected"
    assert Decimal((await page(v))["risk"]["daily"]) == 0


async def test_configuration_change_between_reservation_and_send_withdraws_admission(account, configure, monkeypatch):
    v = account
    await two(v, configure, monkeypatch)
    original = venue_risk.admit

    async def changed(*args, **kwargs):
        approval = await original(*args, **kwargs)
        if kwargs.get("dispatch"):
            configure(entry(v.uid, id="desk", max_order="100", max_daily="150", write_env="FD_FIXTURE_WRITER",
                            allow_auto=True, allow_swap=True))
        return approval

    monkeypatch.setattr(venue_risk, "admit", changed)
    await post(v, "orders", ticket(), 409)
    assert "membership" in (await page(v))["risk"]["reasons"]
    v.client_stub.place.assert_not_awaited()


async def test_upgrade_a_deployed_55_pauses_only_legacy_strategy_grants_and_preserves_history(account):
    v = account
    await prepare(v)
    await authorize_plan(v, "strategy")
    db = v.state.db
    # Reproduce the previous deployment without invoking the ORM bootstrap.
    # The entire rehearsal, including DDL, is rolled back on connection close.
    async with db.engine.connect() as conn:
        await migrate.migrate(conn, db.exchange_source, "venue_55")
        await conn.execute(text("DROP TABLE exchange_strategy_decisions, exchange_strategy_actions, "
                                "exchange_strategy_versions, exchange_portfolio_policies"))
        await conn.execute(text("ALTER TABLE exchange_venue_plans DROP COLUMN source_release, DROP COLUMN grant_id"))
        await conn.execute(text("UPDATE exchange_venue_plans SET status='active' WHERE owner=:uid"), {"uid": v.uid})
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT " + migrate.HEALTHY_SCHEMA))
        row = (await conn.execute(text("SELECT status, source_release, grant_id FROM exchange_venue_plans "
                                       "WHERE owner=:uid"), {"uid": v.uid})).one()
        assert row.status == "paused" and row.source_release is None and isinstance(row.grant_id, UUID)
        await migrate.migrate(conn, db.exchange_source, "venue_55")
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text("SELECT grant_id FROM exchange_venue_plans WHERE owner=:uid"),
                                 {"uid": v.uid}) == row.grant_id
    assert (await desk(v))["plans"][0]["status"] == "active"
    assert (await page(v))["risk"]["limits"] == limits()


async def test_shared_grant_capacity_reserves_remainder_and_never_refunds_spend_on_exit(account):
    v = account
    await prepare(v)
    source, path = await authorize_plan(v)
    other = await funded_source(v, "bot")
    grant = dict(YES, request_id=str(uuid4()), source_id=str(other), budget="100")
    await post(v, "plans", grant, 409)
    await signal(v, source)
    v.client_stub.place.return_value = Snapshot("open", "42", "0")
    assert await venue_plans.sweep(v.state) == (1, 0)
    current = (await page(v))["risk"]
    assert Decimal(current["auto"]) == Decimal(current["allocated"]) == 50
    await post(v, path + "pause", PASSWORD)
    await post(v, "plans", grant, 409)
    await post(v, "plans", dict(grant, budget="50"))
    await post(v, path + "resume", YES, 409)
    assert Decimal((await page(v))["risk"]["allocated"]) == 50
    v.client_stub.place.assert_awaited_once()
