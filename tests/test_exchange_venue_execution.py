"""Exercise the production control plane with disposable PostgreSQL and no network."""
import asyncio
import json
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from fd_paper_trading.execution.service import RateLimiter
from fd_paper_trading.paper_exchange import access, account_lifecycle, venue_plans
from fd_paper_trading.paper_exchange.connections import SandboxOrder
from fd_paper_trading.paper_exchange.demo_records import DemoRun
from fd_paper_trading.paper_exchange.models import Entry, Wallet
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from fd_paper_trading.paper_exchange.venue_config import Account
from fd_paper_trading.paper_exchange.venue_control import manual_evidence
from test_exchange_venue_accounts import balance, configure, entry, snapshot
from test_paper_exchange import BASE, command, user, venue, wallet

PATH = BASE + "/venues"
PASSWORD = {"current_password": "local-practice-123"}
YES = dict(**PASSWORD, confirmation="LIVE desk")
SPOT = dict(symbol="BTCUSDT", product="spot", tick="0.01", step="0.001", minimum="0.001",
            contract_size="1", leverage="1", margin_mode="cash", mark_price="50000", position_mode="net")
SWAP = dict(SPOT, product="swap", step="1", minimum="1", contract_size="0.001", leverage="2", margin_mode="cross")


def ticket(**changes):
    return dict(**YES, request_id=str(uuid4()), product="spot", symbol="BTCUSDT", side="BUY",
                quantity="0.001", price="50000", margin_mode="cash", position_mode="net",
                leverage="1", reduce_only=False) | changes


async def page(v, auth=None):
    response = await v.client.get(PATH, headers=auth or v.auth)
    assert response.status_code == 200, response.text
    assert "dummy-" not in response.text and "123456789" not in response.text
    return response.json()


async def desk(v):
    return (await page(v))["accounts"][0]


async def post(v, action, data=None, expected=200, auth=None):
    if data and "confirmation" in data and "review_id" not in data:
        data = dict(data, review_id=(await desk(v))["review_id"])
    response = await v.client.post(PATH + "/desk/" + action, headers=auth or v.auth, json=data or {})
    assert response.status_code == expected, (action, response.text)
    return response.json()


async def rehearse(v):
    async with v.state.db.session_factory() as db:
        rid, now = uuid4(), access.now()
        db.add(DemoRun(user_id=v.uid, request_id=rid, session_id=uuid4(), binding="fixture",
                       proposal=dict(price="50000", quantity="0.00004"), started_at=now - 4,
                       observed_at=now - 3, cancel_at=now - 2, finished_at=now - 1))
        db.add(SandboxOrder(user_id=v.uid, request_id=rid, venue="okx", binding="fixture",
                            client_id=uuid4().hex, venue_order_id="1", symbol="BTCUSDT", side="BUY",
                            quantity="0.00004", price="50000", filled="0", status="canceled",
                            created_at=now - 4, updated_at=now - 1))
        await db.commit()


@pytest.fixture
async def account(venue, configure, monkeypatch):
    v = venue
    v.state = v.app.state
    v.initial = await wallet(v)
    configure()
    v.uid = UUID((await page(v))["owner_id"])
    v.client_stub = client = AsyncMock()
    monkeypatch.setattr(Account, "client", lambda self, write=False: client)
    client.identity.return_value = "123456789"
    client.read.return_value = snapshot(balances=[balance("USDT", "1000", "1")],
                                        positions=[], instruments=[SPOT, SWAP], events=[])
    client.preflight.side_effect = lambda fields: SPOT if fields["product"] == "spot" else SWAP
    client.place.return_value = Snapshot("open", "42", "0")
    client.cancel.return_value = Snapshot("cancel_pending", "42")
    client.fetch.return_value = Snapshot("canceled", "42", "0")
    configure(entry(v.uid, id="desk", max_order="100", max_daily="150", max_leverage=3,
                    write_env="FD_FIXTURE_WRITER", allow_auto=True, allow_swap=True))
    monkeypatch.setattr(v.state, "settings", v.state.settings.model_copy(update={
        "live_production_enabled": True, "live_kill_switch": False,
    }))
    monkeypatch.setattr(v.state, "public_quotes", True)
    monkeypatch.setattr(v.state, "access_limiter", RateLimiter(rate=10, burst=50))
    monkeypatch.setattr(type(v.state.exchange_runtime), "leader", property(lambda _: True))
    monkeypatch.setenv("FD_VENUE_EXECUTION", "1")
    return v


@pytest.fixture
async def armed(account):
    v = account
    await rehearse(v)
    await post(v, "sync")
    await post(v, "arm", YES)
    assert (await desk(v))["armed"]
    return v


async def test_owner_rehearsal_operator_identity_rotation_and_no_paper_routing(account, monkeypatch):
    v = account
    other = await user(v.client)
    assert not (await page(v, other))["accounts"]
    await post(v, "sync", expected=404, auth=other)
    await post(v, "sync")
    await post(v, "arm", YES, 409)
    await rehearse(v)
    monkeypatch.delenv("FD_VENUE_EXECUTION")
    await post(v, "arm", YES, 403)
    monkeypatch.setenv("FD_VENUE_EXECUTION", "1")
    monkeypatch.setattr(v.state, "public_quotes", False)
    await post(v, "arm", YES, 403)
    monkeypatch.setattr(v.state, "public_quotes", True)
    await post(v, "arm", dict(YES, confirmation="LIVE other"), 403)
    await post(v, "arm", dict(YES, current_password="wrong"), 403)
    v.client_stub.identity.return_value = "7"
    await post(v, "arm", YES, 403)
    v.client_stub.identity.return_value = "123456789"
    await post(v, "arm", YES)
    previous = (await desk(v))["review_id"]
    monkeypatch.setenv("FD_FIXTURE_WRITER_SECRET", "dummy-replacement")
    await post(v, "orders", ticket(review_id=previous), 409)
    await post(v, "orders", ticket(), 403)
    assert not (await desk(v))["armed"]
    v.client_stub.place.assert_not_called()
    assert await wallet(v) == v.initial


async def test_halt_wins_race_with_pending_activation(account):
    v = account
    await rehearse(v)
    await post(v, "sync")
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(**kwargs):
        started.set()
        await asyncio.wait_for(release.wait(), 15)
        return "123456789"

    v.client_stub.identity.side_effect = slow
    pending = asyncio.create_task(post(v, "arm", YES, 409))
    await asyncio.wait_for(started.wait(), 10)
    await post(v, "halt", PASSWORD)
    release.set()
    await pending
    assert (await desk(v))["halted"]


def checks(row):
    return {item["id"]: item["passed"] for item in row["checks"]}


async def test_permission_readback_is_independent_of_execution_and_expires(account, monkeypatch):
    v = account
    monkeypatch.delenv("FD_VENUE_EXECUTION")
    row = await desk(v)
    assert checks(row)["credentials"] and not checks(row)["verified_keys"]
    assert not checks(row)["operator"] and not row["armed"]
    review = dict(PASSWORD, review_id=row["review_id"])
    await post(v, "check-keys", dict(review, current_password="wrong"), 403)
    await post(v, "check-keys", dict(review, review_id="0" * 64), 409)
    v.client_stub.identity.assert_not_awaited()
    await post(v, "check-keys", review)
    assert [c.kwargs for c in v.client_stub.identity.await_args_list] == [{"write": False}, {"write": True}]
    v.client_stub.place.assert_not_awaited()
    v.client_stub.cancel.assert_not_awaited()
    v.client_stub.read.assert_not_awaited()
    row = await desk(v)
    assert checks(row)["verified_keys"] and checks(await page(v))["verified_keys"]
    report = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert report.status_code == 200 and "no-store" in report.headers["cache-control"]
    for private in ("desk", "dummy-", "123456789", str(v.uid), row["review_id"], "USDT", "balances"):
        assert private not in report.text
    assert report.json()["okx_demo"] is None and checks(report.json()["accounts"][0])["verified_keys"]
    assert not row["armed"] and not row["writable"] and not checks(row)["rehearsal"]
    await post(v, "orders", ticket(), 403)
    v.client_stub.identity.side_effect = ["123456789", "5555"]
    review["review_id"] = row["review_id"]
    await post(v, "check-keys", review, 403)
    assert not checks(await desk(v))["verified_keys"]
    v.client_stub.identity.side_effect = None
    await post(v, "check-keys", review)
    now = (await desk(v))["keys_checked_at"]
    monkeypatch.setattr(access, "now", lambda: now + 121)
    assert not checks(await desk(v))["verified_keys"]


async def test_operator_can_verify_both_keys_with_zero_budgets(account, configure):
    v = account
    configure(entry(v.uid, id="desk", write_env="FD_FIXTURE_WRITER"))
    row = await desk(v)
    assert checks(row)["credentials"] and not checks(row)["limits"] and not row["can_write"]
    await post(v, "check-keys", dict(PASSWORD, review_id=row["review_id"]))
    row = await desk(v)
    assert checks(row)["verified_keys"] and not row["writable"] and not row["armed"]
    await post(v, "arm", YES, 403)
    v.client_stub.place.assert_not_awaited()


async def test_key_rotation_in_flight_cannot_attest_another_identity(account, monkeypatch):
    v = account
    row = await desk(v)

    async def rotate(*, write):
        if write:
            monkeypatch.setenv("FD_FIXTURE_WRITER_SECRET", "fixture-another")
        return "123456789"

    v.client_stub.identity.side_effect = rotate
    await post(v, "check-keys", dict(PASSWORD, review_id=row["review_id"]), 409)
    assert not checks(await desk(v))["verified_keys"]
    assert not (await desk(v))["armed"]


async def test_old_terminal_order_is_not_an_okx_rehearsal(account):
    v = account
    async with v.state.db.session_factory() as db:
        db.add(SandboxOrder(user_id=v.uid, request_id=uuid4(), venue="okx", binding="fixture",
                            client_id=uuid4().hex, venue_order_id="123", symbol="BTCUSDT", side="BUY",
                            quantity="0.001", price="50000", filled="0", status="canceled",
                            created_at=access.now(), updated_at=access.now()))
        await db.commit()
    await post(v, "sync")
    assert not (await desk(v))["rehearsed"]
    await post(v, "arm", YES, 409)
    v.client_stub.place.assert_not_awaited()


async def test_removed_pair_unimported_local_order_still_gets_history_and_original_cancel(armed, configure):
    v, order = armed, ticket()
    await post(v, "orders", order)
    configure(entry(v.uid, id="desk", max_order="100", max_daily="150", write_env="FD_FIXTURE_WRITER",
                    spot_symbols=["ETHUSDT"]))
    v.client_stub.read.return_value.update(instruments=[], events=[])
    await post(v, "sync")
    assert v.client_stub.read.await_args.kwargs["history_symbols"] == ("BTCUSDT",)
    assert not (await desk(v))["armed"]

    path = "orders/" + order["request_id"]
    await post(v, path + "/cancel", PASSWORD)
    assert v.client_stub.cancel.await_args.args[-2:] == ("BTCUSDT", "42")
    await post(v, path + "/refresh")
    await post(v, "sync")
    assert v.client_stub.read.await_args.kwargs["history_symbols"] == ()
    assert (await desk(v))["orders"][0]["status"] == "canceled"


async def test_unknown_does_not_retry_and_late_fill_wins_over_cancel(armed):
    v = armed
    v.client_stub.place.side_effect = VenueError("unavailable")
    order = ticket()
    await post(v, "orders", order, 409)
    assert (await desk(v))["orders"][0]["status"] == "unknown"
    await post(v, "orders", order)
    await post(v, "orders", dict(order, side="SELL"), 409)
    await post(v, "orders", ticket(), 409)
    v.client_stub.place.assert_awaited_once()
    v.client_stub.fetch.return_value = Snapshot("partial", "42", "0.0005")
    await post(v, "halt", PASSWORD, 409)
    assert (await desk(v))["orders"][0]["status"] == "cancel_pending"
    v.client_stub.fetch.return_value = Snapshot("filled", "42", "0.001")
    assert await venue_plans.sweep(v.state) == (1, 0)
    row = await desk(v)
    assert row["halted"] and row["orders"][0]["status"] == "filled"
    v.client_stub.cancel.assert_awaited_once()
    assert v.client_stub.cancel.await_args.args[-1] == "42"
    assert v.client_stub.fetch.await_args.args[-1] == "42"
    await post(v, "orders", ticket(), 403)
    assert await wallet(v) == v.initial


async def test_concurrent_reservation_replay_limits_and_mismatched_receipt(armed):
    v = armed
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(*args):
        started.set()
        await asyncio.wait_for(release.wait(), 20)
        return Snapshot("open", "42", "0")

    v.client_stub.place.side_effect = slow
    order = ticket(quantity="0.002")
    pending = asyncio.create_task(post(v, "orders", order))
    await asyncio.wait_for(started.wait(), 10)
    await asyncio.gather(*(post(v, "orders", order) for _ in range(4)), post(v, "orders", ticket(), 409))
    release.set()
    await pending
    v.client_stub.place.assert_awaited_once()
    await post(v, "orders", ticket(quantity="0.002"), 409)
    path = "orders/" + order["request_id"]
    v.client_stub.fetch.return_value = Snapshot("filled", "43", "0.002")
    await post(v, path + "/refresh", expected=409)
    assert (await desk(v))["orders"][0]["status"] == "unknown"
    v.client_stub.fetch.return_value = Snapshot("open", "42", "0")
    await post(v, path + "/refresh")
    await post(v, path + "/cancel", PASSWORD)
    v.client_stub.fetch.return_value = Snapshot("canceled", "42", "0")
    await post(v, path + "/refresh")
    assert (await desk(v))["orders"][0]["status"] == "canceled"
    await post(v, "orders", ticket(quantity="0.002"), 409)


async def test_swap_position_guard_and_reduce_only_during_failed_sync(armed):
    v = armed
    swap = ticket(product="swap", leverage="2", margin_mode="cross", quantity="1")
    await post(v, "orders", dict(swap, leverage="4"), 409)
    await post(v, "orders", dict(swap, price="54000"), 409)
    await post(v, "orders", dict(swap, quantity="1.1"), 422)
    await post(v, "orders", dict(swap, quantity="3"), 409)
    pos = dict(snapshot()["positions"][0], margin_mode="cross", margin_ratio="1.1")
    v.client_stub.read.return_value["positions"] = [pos]
    await post(v, "sync")
    await post(v, "sync")
    await post(v, "orders", swap, 409)
    v.client_stub.read.side_effect = VenueError("unavailable")
    await post(v, "sync", expected=503)
    await post(v, "orders", ticket(), 409)
    await post(v, "orders", dict(swap, reduce_only=True), 409)
    await post(v, "orders", dict(swap, reduce_only=True, side="SELL"))
    v.client_stub.place.assert_awaited_once()
    assert v.client_stub.place.await_args.args[1]["reduce_only"] is True


async def signal(v, source, *, side="BUY", age=0, sample_age=None):
    async with v.state.db.session_factory() as db:
        w = await db.get(Wallet, v.uid)
        w.sequence += 1
        db.add(Entry(user_id=v.uid, sequence=w.sequence, kind="COPY_" + side, amount=0,
                     balance=w.available, occurred_at=access.now() - age,
                     detail=dict(symbol="BTCUSDT", copy_id=str(source), strategy_release=str(source),
                                 source="public", sample=access.now() - (age if sample_age is None else sample_age),
                                 price="50000", quantity="0.001")))
        await db.commit()


async def funded_source(v, origin):
    # The same database also runs the paper sweeper. Fund valid sources
    # through the production entry points so every later worker can read them.
    terms = dict(quoted_at=v.clock.now, budget="100")
    if origin == "strategy":
        plan = await command(v, "/strategies", symbol="BTCUSDT", template="dca",
                             params={"interval_bars": 1, "quantity": 0.001}, **terms)
    elif origin == "bot":
        plan = await command(v, "/bots", symbol="BTCUSDT", bot="dca", fixed="40", interval_bars=6, **terms)
    else:
        plan = await command(v, "/copies", leader="atlas", fixed="50", mirror=False, **terms)
    return UUID(plan["id"])


async def authorize_plan(v, origin="copy"):
    source, pid = await funded_source(v, origin), str(uuid4())
    await signal(v, source)
    grant = dict(YES, source_id=str(source), request_id=pid, budget="100")
    if origin == "strategy":
        grant["source_release"] = str(source)
    await post(v, "plans", grant)
    return source, f"plans/{pid}/"


async def sync_fills(v, *, total="0.001", fee="0", order="42"):
    v.client_stub.read.return_value.update(
        balances=[balance("USDT", "950", "1"), balance("BTC", total, "50000")],
        events=[dict(id="4711", order_id=order, kind="fill", symbol="BTCUSDT", product="spot",
                     side="BUY", quantity="0.001", price="50000", fee=fee, fee_asset="BTC",
                     status="filled", at=access.now())],
    )
    if total == "1":
        v.client_stub.read.return_value["movements"].append(
            dict(id="out", kind="transfer", at=access.now(), asset="BTC", amount="-0.001"))
    await post(v, "sync")
    await post(v, "sync")
    # A same-size fill for a different order cannot confirm a local execution.
    assert (await desk(v))["matched"] == (order == "42")


@pytest.mark.parametrize(("total", "fee", "order"), [
    ("1.000999", "-0.000001", "42"),  # Fees in BTC leave less than a full lot.
    ("1.001", "0", "9999"),  # Fills on a different order cannot fund the plan.
    ("1", "0", "42"),  # An external withdrawal removed the plan's inventory.
])
async def test_auto_sale_cannot_use_preexisting_personal_balance(armed, total, fee, order):
    v = armed
    v.client_stub.read.return_value["balances"].append(balance("BTC", "1", "50000"))
    v.client_stub.read.return_value["movements"] = [
        dict(id="in", kind="transfer", at=access.now(), asset="BTC", amount="1")]
    await post(v, "sync")
    await post(v, "sync")
    source, _ = await authorize_plan(v)
    await signal(v, source)
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    assert await venue_plans.sweep(v.state) == (1, 0)
    await sync_fills(v, total=total, fee=fee, order=order)
    await signal(v, source, side="SELL")
    assert await venue_plans.sweep(v.state) == (1, 1)
    v.client_stub.place.assert_awaited_once()
    assert (await desk(v))["plans"][0]["status"] == "paused"


@pytest.mark.parametrize("origin", ["copy", "strategy", "bot"])
async def test_explicit_grant_skips_history_and_paused_signals_and_tracks_inventory(armed, origin):
    v = armed
    source, path = await authorize_plan(v, origin)
    resume = dict(YES, source_release=str(source)) if origin == "strategy" else YES
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.place.assert_not_called()
    await signal(v, source, side="SELL")
    assert await venue_plans.sweep(v.state) == (1, 1)
    assert (await desk(v))["plans"][0]["status"] == "paused"
    await post(v, path + "resume", resume)
    await signal(v, source, age=90)
    assert await venue_plans.sweep(v.state) == (1, 1)
    v.client_stub.place.assert_not_called()
    await post(v, path + "resume", resume)
    await signal(v, source)
    v.client_stub.place.return_value = Snapshot("filled", "42", "0.001")
    await venue_plans.sweep(v.state)
    await venue_plans.sweep(v.state)
    v.client_stub.place.assert_awaited_once()
    await post(v, path + "pause", PASSWORD)
    await sync_fills(v)
    v.client_stub.place.return_value = Snapshot("filled", "43", "0.001")
    await signal(v, source)
    await post(v, path + "resume", resume)
    await signal(v, source, side="SELL")
    assert await venue_plans.sweep(v.state) == (1, 0)
    assert v.client_stub.place.await_count == 2
    await signal(v, source)
    assert await venue_plans.sweep(v.state) == (1, 1)
    plan = (await desk(v))["plans"][0]
    assert plan["status"] == "paused" and plan["used"] == "100.00000000"
    await post(v, path + "exit", PASSWORD)
    await post(v, path + "resume", resume, 409)
    assert (await desk(v))["plans"][0]["status"] == "exited"


async def test_account_revocation_clears_authorization(armed):
    v = armed
    async with v.state.db.session_factory() as db:
        await access.locked_user(db, v.uid)
        await account_lifecycle.revoke_all(db, v.uid)
        await db.commit()
    assert (await v.client.get(PATH, headers=v.auth)).status_code == 401
    from sqlalchemy import select
    from fd_paper_trading.paper_exchange.venue_control import Control, VenueAudit
    async with v.state.db.session_factory() as db:
        ctl = await db.scalar(select(Control).where(Control.owner == v.uid))
        assert ctl.permit is None
        assert await db.scalar(select(VenueAudit).where(VenueAudit.owner == v.uid, VenueAudit.action == "revoke"))


async def test_operator_stop_can_finish_for_a_frozen_login_without_rearming(armed, monkeypatch):
    v = armed
    await post(v, "orders", ticket())
    async with v.state.db.session_factory() as db:
        owner = await access.locked_user(db, v.uid)
        owner.is_active = False
        await account_lifecycle.revoke_all(db, v.uid)
        await db.commit()
    await venue_plans.sweep(v.state)
    v.client_stub.cancel.assert_not_called()
    monkeypatch.setattr(v.state.settings, "live_kill_switch", True)
    v.client_stub.cancel.return_value = Snapshot("canceled", "42", "0")
    assert await venue_plans.sweep(v.state) == (1, 0)
    v.client_stub.cancel.assert_awaited_once()
    v.client_stub.place.assert_awaited_once()


@pytest.mark.parametrize("change", [{"tick": "0.1"}, {"step": "0.002"}, {"minimum": "0.01"},
                                    {"symbol": "ETHUSDT"}, {"min_notional": "10"}])
async def test_market_terms_changed_since_review_block_reservation(armed, change):
    armed.client_stub.preflight.side_effect = None
    armed.client_stub.preflight.return_value = SPOT | change
    await post(armed, "orders", ticket(), 409)
    armed.client_stub.place.assert_not_awaited()
    assert not (await desk(armed))["orders"]


async def test_halt_during_preflight_invalidates_pending_submission(armed):
    v = armed
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(_fields):
        started.set()
        await asyncio.wait_for(release.wait(), 15)

    v.client_stub.preflight.side_effect = slow
    pending = asyncio.create_task(post(v, "orders", ticket(), 403))
    await asyncio.wait_for(started.wait(), 10)
    v.state.access_limiter = RateLimiter(rate=0.01, burst=1)
    assert v.state.access_limiter.allow(v.uid)
    await post(v, "halt", PASSWORD)
    release.set()
    await pending
    v.client_stub.place.assert_not_called()
    assert not (await desk(v))["orders"]


def test_acceptance_never_defaults_to_verified(tmp_path, monkeypatch):
    path = tmp_path / "evidence.json"
    monkeypatch.setenv("FD_VENUE_EVIDENCE_FILE", str(path))
    assert not manual_evidence()
    now = access.now()
    record = dict(passed=True, at=now, reference="local-test")
    path.write_text(json.dumps(dict(backup=record, device=dict(record, at=now - 31 * 86400))))
    assert manual_evidence() == {"backup": True}
