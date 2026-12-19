"""Startup reconciliation, held-on-mismatch, and stable live order identity."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.execution import OrderRejected
from fd_paper_trading.live.gate import LiveGateError, assert_live_allowed, enable
from fd_paper_trading.live.reconcile import (
    apply,
    compare_positions,
    reconcile_account,
)
from fd_paper_trading.live.submit import LiveOrderSubmitter, client_order_id_for
from fd_paper_trading.persistence.models import Account, Order


def _account():
    return SimpleNamespace(live_execution={})


def test_positions_compare_in_both_directions():
    ok = compare_positions({"AAPL.US": Decimal("1")}, {"AAPL.US": Decimal("1")})
    assert ok.ok
    missing_venue = compare_positions({"AAPL.US": Decimal("1")}, {})
    missing_local = compare_positions({}, {"BTC.US": Decimal("0.5")})
    assert not missing_venue.ok and "AAPL.US" in missing_venue.mismatches[0]
    assert not missing_local.ok and "BTC.US" in missing_local.mismatches[0]


@pytest.mark.parametrize("amount", [None, "", "invalid", "NaN", "Infinity", "-Infinity"])
def test_invalid_amounts_never_reconcile_as_flat_or_match_each_other(amount):
    broken = {"BTC.US": amount}
    assert not compare_positions({}, broken).ok
    assert not compare_positions(broken, {}).ok
    assert not compare_positions(broken, broken).ok


@pytest.mark.asyncio
async def test_mismatch_holds_live_and_clean_run_clears_it():
    account = _account()
    enable(account, venue="BINANCE", environment="testnet", credential_ref="k8s:x")

    async def venue_snapshot(_account):
        return {"BTC-USD.US": Decimal("0.5")}

    report = await reconcile_account(account, {}, venue_snapshot)
    assert not report.ok
    with pytest.raises(LiveGateError) as exc:
        assert_live_allowed(account)
    assert exc.value.code == "live_held"

    async def matching(_account):
        return {"BTC-USD.US": Decimal("0.5")}

    clean = await reconcile_account(account, {"BTC-USD.US": Decimal("0.5")}, matching)
    assert clean.ok
    assert_live_allowed(account)  # hold cleared by a clean reconciliation


@pytest.mark.asyncio
async def test_unanswered_snapshot_holds_never_matches():
    account = _account()
    enable(account, venue="BINANCE", environment="testnet", credential_ref="k8s:x")

    async def broken(_account):
        raise TimeoutError("venue unreachable?signature=sensitive-value")

    report = await reconcile_account(account, {}, broken)
    assert not report.ok
    assert "unavailable" in report.mismatches[0]
    assert account.live_execution["held"] == "reconciliation_mismatch"
    assert "sensitive-value" not in account.live_execution["held_reason"]


def test_clean_report_clears_hold():
    account = _account()
    apply(account, compare_positions({}, {}))
    assert "held" not in account.live_execution


def test_retried_submission_reaches_the_venue_once():
    calls = []
    submitter = LiveOrderSubmitter(
        lambda coid, order, run_id: calls.append((coid, run_id))
    )
    run_id = uuid4()
    order = SimpleNamespace(id=uuid4(), client_order_id=None, strategy_run_id=run_id)

    first = submitter.submit(order)
    retried = submitter.submit(order)

    assert len(calls) == 1
    assert first == retried
    assert first.client_order_id == client_order_id_for(order)
    # Attribution survives the retry: a live fill can be traced to the run.
    assert first.strategy_run_id == str(run_id)


def test_client_identity_is_stable_and_distinct():
    a = SimpleNamespace(id=uuid4(), client_order_id=None)
    b = SimpleNamespace(id=uuid4(), client_order_id="user-supplied")
    assert client_order_id_for(a) == client_order_id_for(a)
    assert client_order_id_for(a) != client_order_id_for(b)
    assert client_order_id_for(b) == "user-supplied"


@pytest.fixture
async def mixed_book(app, client, auth_headers, create_account):
    headers = await auth_headers("live-kill@example.com")
    aid = (await create_account(headers, starting_balance=Decimal("100000"))).json()["id"]
    result = await client.put(f"/api/v1/accounts/{aid}/live", json={
        "enabled": True, "venue": "BINANCE", "environment": "testnet", "credential_ref": "k8s:x",
    }, headers=headers)
    assert result.status_code == 200
    async with app.state.db.session_factory() as session:
        account = await session.get(Account, UUID(aid))
        common = dict(account_id=account.id, user_id=account.user_id, instrument_id="AAPL.SIM",
                      symbol="AAPL", side="BUY", quantity=Decimal("1"), status="OPEN")
        # A local AAPL quote would trigger this BUY immediately if the scanner
        # failed to limit itself to paper execution.
        live = Order(**common, order_type="STOP", stop_price=Decimal("1"),
                     client_order_id="venue-client-id", execution_mode="live")
        paper = Order(**common, order_type="LIMIT", limit_price=Decimal("1"), execution_mode="paper")
        session.add_all([live, paper])
        await session.commit()
        return headers, aid, str(live.id), str(paper.id)


@pytest.mark.parametrize("scope", ["account", "global"])
async def test_kill_switch_stops_routing_without_fabricating_cancellations(
    app, client, mixed_book, monkeypatch, scope,
):
    headers, aid, live, paper = mixed_book
    path = f"/api/v1/accounts/{aid}/live"
    if scope == "account":
        result = await client.delete(path, headers=headers)
        assert result.status_code == 200 and result.json()["enabled"] is False
        assert result.json()["held"]
    else:
        monkeypatch.setattr(app.state.settings, "live_kill_switch", True)
        async with app.router.lifespan_context(app):
            pass
    state = (await client.get(path, headers=headers)).json()
    assert state["held"] and "1 outstanding live order" in state["held_reason"]
    for oid in (live, paper):
        saved = (await client.get(f"/api/v1/orders/{oid}", headers=headers)).json()
        assert saved["status"] == "OPEN" and not saved["fills"]


async def test_live_orders_cannot_be_amended_cancelled_or_reset_as_paper(client, mixed_book, place_order):
    headers, aid, live, paper = mixed_book
    path = f"/api/v1/orders/{live}"
    for result in (
        await client.patch(path, headers=headers, json={"quantity": "2"}),
        await client.patch(path, headers=headers, json={"quantity": "2", "execution_mode": "paper"}),
        await client.delete(path, headers=headers),
    ):
        assert result.status_code == 400 and result.json()["error"]["code"] == "paper_only"
    replay = await place_order(headers, aid, client_order_id="venue-client-id")
    assert replay.status_code == 400 and replay.json()["error"]["code"] == "execution_mode_conflict"
    reset = await client.post(f"/api/v1/accounts/{aid}/reset", json={}, headers=headers)
    assert reset.status_code == 409 and reset.json()["error"]["code"] == "venue_orders_pending"
    bulk = await client.delete(f"/api/v1/accounts/{aid}/orders", headers=headers)
    assert [row["id"] for row in bulk.json()] == [paper]
    assert (await client.get(path, headers=headers)).json()["status"] == "OPEN"


async def test_live_stops_cannot_trigger_either_paper_execution_path(app, client, mixed_book, place_order):
    headers, aid, live, _ = mixed_book
    assert UUID(aid) not in await app.state.stop_sweeper.accounts_with_resting_stops()
    assert (await place_order(headers, aid, symbol="AAPL", quantity="1")).status_code == 202
    saved = (await client.get(f"/api/v1/orders/{live}", headers=headers)).json()
    assert saved["status"] == "OPEN" and saved["triggered_at"] is None and not saved["fills"]
    service = app.state.execution_service
    async with app.state.db.session_factory() as session:
        account = await session.get(Account, UUID(aid))
        order = await session.get(Order, UUID(live))
        with pytest.raises(OrderRejected, match="only accepts paper"):
            await service.place_order(session, account, "AAPL", "BUY", "MARKET", Decimal(1), execution_mode="live")
        with pytest.raises(OrderRejected, match="Cancel non-paper"):
            await service.cancel_order(session, order)
        with pytest.raises(OrderRejected, match="Modify non-paper"):
            await service.replace_order(session, account, order, quantity=Decimal(2))


async def test_amendment_inherits_execution_mode(app, client, mixed_book, monkeypatch):
    headers, aid, _, _ = mixed_book
    monkeypatch.setattr(app.state.execution_service.provider, "is_simulated", False)
    placed = await client.post("/api/v1/orders", headers=headers, json={
        "account_id": aid, "symbol": "AAPL", "side": "BUY", "order_type": "LIMIT",
        "quantity": "1", "limit_price": "1", "execution_mode": "paper_live",
    })
    assert placed.status_code == 202
    path = f"/api/v1/orders/{placed.json()['id']}"
    switch = await client.patch(path, headers=headers, json={"quantity": "2", "execution_mode": "paper"})
    assert switch.status_code == 400 and switch.json()["error"]["code"] == "execution_mode_conflict"
    amended = await client.patch(path, headers=headers, json={"quantity": "2"})
    assert amended.status_code == 200 and amended.json()["execution_mode"] == "paper_live"
