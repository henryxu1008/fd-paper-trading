"""Compose failures across durable reservations, transport, recovery and statements.

Only the adapter boundary is scripted. ASGI requests use independent sessions,
the actual queue/plan code and committed rows in a fresh PostgreSQL clone.
"""
import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from fd_paper_trading.paper_exchange import venue_plans
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_control import VenueOrder
from fd_paper_trading.paper_exchange.venue_statement import VenueDay, VenuePosting
from test_exchange_order_center import fill, read, remote_order
from test_exchange_portfolio_risk import prepare
from test_exchange_strategy_versions import grant_source
from test_exchange_venue_accounts import balance, configure
from test_exchange_venue_execution import (
    PASSWORD, PATH, YES, account, armed, authorize_plan, desk, funded_source, page, post, signal, ticket,
)
from test_paper_exchange import venue, wallet

pytestmark = pytest.mark.exchange_replay


def states(trace):
    return {s["stage"]: s["state"] for s in trace["steps"]}


@pytest.mark.parametrize("outcome", ["canceled", "filled"])
@pytest.mark.parametrize("lost", [True, False], ids=["lost-placement", "acknowledged"])
async def test_partial_disconnect_cancel_and_overlapping_history(armed, monkeypatch, lost, outcome):
    v = armed
    clock = v.clock.freeze_access(monkeypatch)
    clock.advance(2)
    client = v.client_stub
    body = ticket()
    rid = body["request_id"]
    path = "orders/" + rid
    partial = Snapshot("partial", "42", "0.0004")
    final = Snapshot(outcome, "42", "0.001" if outcome == "filled" else "0.0004")
    client.place.side_effect = [VenueError("unavailable") if lost else partial]
    client.fetch.side_effect = [partial, VenueError("unavailable"), final]
    client.cancel.side_effect = [VenueError("unavailable")]

    async def observe(status):
        info = await read(v, "/live/" + rid)
        assert info["order"]["status"] == status
        client.place.assert_awaited_once()
        return info["diagnostics"]

    await post(v, "orders", body, 409 if lost else 200)
    await post(v, "orders", body)
    if lost:
        assert (await observe("unknown"))["next"] == "verify_order"
    await post(v, path + "/refresh")
    assert states(await observe("partial"))["fills"] == "missing"
    await post(v, path + "/cancel", PASSWORD, 503)
    await post(v, path + "/refresh", expected=503)
    assert (await observe("cancel_pending"))["next"] == "verify_order"
    clock.advance(1)
    await v.state.db.engine.dispose()  # no pooled connection or session survives the break
    assert await venue_plans.sweep(v.state) == (1, 0)
    assert (await observe(outcome))["next"] == "reconcile"
    client.cancel.assert_awaited_once()
    assert client.fetch.await_count == 3
    assert {args.args[0] for args in client.fetch.await_args_list} == {client.place.await_args.args[0]}

    # A delayed partial receipt arrives after the final fill. Subsequent
    # overlapping pages invert the arrival order. Fees must post only once.
    events = [remote_order(status=outcome, filled=final.filled, at=clock.now),
              fill(at=clock.now - 1, quantity=partial.filled)]
    if outcome == "filled":
        events.insert(0, fill(at=clock.now, id="78", quantity="0.0006"))
    count = len(events) - 1
    cash = 1000 - Decimal(final.filled) * 50000 - Decimal("0.01") * count
    client.read.return_value.update(events=events, balances=[
        balance("USDT", str(cash), "1"), balance("BTC", final.filled, "50000"),
    ])
    for _ in range(2):
        clock.advance(2)
        await post(v, "sync")
        events.reverse()
    assert (await desk(v))["matched"]
    trace = await observe(outcome)
    assert trace["reason"] is None and trace["next"] == "none"
    assert all(s == "recorded" for s in states(trace).values())
    assert states(trace).keys() >= {"reservation", "submission", "receipt", "fills", "ledger", "reconciliation"}
    detail = await read(v, "/live/" + rid)
    assert Decimal(detail["attributed"]) == Decimal(final.filled)
    assert Decimal(detail["fees"][0]["amount"]) == Decimal("-0.01") * count
    async with v.state.db.session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(VenueOrder)) == 1
        assert await db.scalar(select(func.count()).select_from(VenuePosting)) == count
    assert await wallet(v) == v.initial


async def test_competing_automatic_grants_cannot_overbook_the_last_budget(account):
    v = account
    await prepare(v)
    plans = [await funded_source(v, kind) for kind in ("copy", "bot")]
    proof = (await desk(v))["review_id"]
    grants = [dict(YES, request_id=str(uuid4()), source_id=str(s), budget="100", review_id=proof) for s in plans]
    results = await asyncio.gather(*(v.client.post(PATH + "/desk/plans", headers=v.auth, json=g) for g in grants))
    assert sorted(r.status_code for r in results) == [200, 409]
    refusal = next(r for r in results if r.status_code == 409).json()["error"]
    assert dict(field="risk", code="auto") in refusal["fields"]
    [approved] = (await desk(v))["plans"]
    assert Decimal((await page(v))["risk"]["allocated"]) == 100
    for source in plans:
        await signal(v, source)
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.place.assert_awaited_once()
    [order] = (await desk(v))["orders"]
    assert order["plan_id"] == approved["id"]
    risk = (await page(v))["risk"]
    assert Decimal(risk["allocated"]) == Decimal(risk["auto"]) == 50


async def test_quantity_match_alone_cannot_prove_a_restored_ledger(armed, monkeypatch):
    v = armed
    clock = v.clock.freeze_access(monkeypatch)
    clock.advance(2)
    body = ticket()
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    await post(v, "orders", body)
    v.client_stub.read.return_value.update(events=[remote_order(at=clock.now), fill(at=clock.now)],
                                           balances=[balance("USDT", "949.99", "1"), balance("BTC", "0.001", "50000")])
    clock.advance(1)
    await post(v, "sync")
    path = "/live/" + body["request_id"]
    assert states((await read(v, path))["diagnostics"])["reconciliation"] == "recorded"
    async with v.state.db.session_factory.begin() as db:
        day = (await db.scalars(select(VenueDay).where(VenueDay.owner == v.uid)
                                .order_by(VenueDay.day.desc()))).first()
        day.blocked = True
    blocked = (await read(v, path))["diagnostics"]
    assert blocked["reason"] == "statement_mismatch" and states(blocked)["reconciliation"] == "conflict"
    async with v.state.db.session_factory.begin() as db:
        posting = (await db.scalars(select(VenuePosting).where(VenuePosting.owner == v.uid))).one()
        posting.data = dict(posting.data, legs=[])
    incomplete = (await read(v, path))["diagnostics"]
    assert states(incomplete)["fills"] == "recorded" and states(incomplete)["ledger"] == "missing"
    assert incomplete["next"] == "reconcile" and incomplete["reason"] == "no_evidence"


async def test_risk_refusal_before_reservation_is_scoped_to_current_grant(account):
    v = account
    await prepare(v, max_pending="25")
    source, path = await authorize_plan(v)
    await signal(v, source)
    assert await venue_plans.sweep(v.state) == (1, 1)
    [plan] = (await desk(v))["plans"]
    assert plan["blocked"]["reason"] == "risk" and plan["blocked"]["risks"] == ["pending"]
    assert plan["status"] == "paused" and not (await read(v, environment="live"))["items"]
    await post(v, path + "resume", YES)
    [resumed] = (await desk(v))["plans"]
    assert resumed["status"] == "active" and resumed["blocked"] is None
    v.client_stub.place.assert_not_awaited()


def test_audit_and_public_error_share_only_local_risk_codes():
    from unittest.mock import Mock
    from fd_paper_trading.paper_exchange.venue_control import audit, risk_codes

    for code in ("risk", "noisy-response"):
        error = VenueError(code, risks=["daily", "noisy-response", "daily"])
        db = Mock()
        audit(db, Mock(), "plan_blocked", refusal=error)
        evidence = db.add.call_args.args[0].diagnosis
        assert evidence["risks"] == risk_codes(error) == (["daily"] if code == "risk" else [])
        assert evidence["reason"] == ("risk" if code == "risk" else "no_evidence")


async def test_order_references_the_exact_strategy_fill_and_its_evidence(account, monkeypatch):
    v = account
    _, pid, _, now = await grant_source(v, monkeypatch)
    v.clock.now = now
    assert (await v.state.exchange_sweeper.sweep())[1] == 0
    assert await venue_plans.sweep(v.state) == (1, 0)
    [order] = (await desk(v))["orders"]
    detail = await read(v, "/live/" + order["request_id"])
    trace = detail["diagnostics"]
    assert trace["next"] == "monitor" and trace["plan_id"] == pid
    assert states(trace)["signal"] == states(trace)["market"] == "recorded"
    original = await read(v, "/paper/" + trace["source_order"])
    assert original["order"]["source"] == "strategy"
    assert original["events"][0]["event_id"] == trace["source_order"].removeprefix("copy-")
    assert original["diagnostics"]["steps"][:2] == trace["steps"][:2]
    v.client_stub.place.assert_awaited_once()
