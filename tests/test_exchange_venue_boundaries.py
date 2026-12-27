"""Offline contracts at the boundaries between authority, dispatch and durable receipts."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from fd_paper_trading.paper_exchange import access, venue_control, venue_lifecycle, venue_native
from fd_paper_trading.paper_exchange.order_history import OrderChange
from fd_paper_trading.paper_exchange.order_wire import Snapshot
from fd_paper_trading.paper_exchange.venue_adapter import Adapter, Site
from fd_paper_trading.paper_exchange.venue_bindings import bindings
from fd_paper_trading.paper_exchange.venue_config import accounts
from fd_paper_trading.paper_exchange.venue_errors import VenueError
from fd_paper_trading.paper_exchange.venue_models import Amendment, Control, VenueOrder
from fd_paper_trading.paper_exchange.venue_native_wire import LimitReport
from fd_paper_trading.paper_exchange.venue_refresh import Source
from fd_paper_trading.paper_exchange.venue_rules import spot_rules
from fd_paper_trading.paper_exchange.venue_snapshots import VenueSnapshot, snapshot_view
from fd_paper_trading.paper_exchange.venue_streams import Streams
from fd_paper_trading.paper_exchange.venue_subscription import live_status, sandbox_status
from test_exchange_venue_accounts import configure, entry


def account():
    return SimpleNamespace(
        id="desk", owner=uuid4(), binding="binding", adapter=Adapter("okx", Site.GLOBAL, False),
        key_id=lambda write=False: "writer" if write else "reader", private_stream=True,
        max_order=100, max_daily=200, max_leverage=1, allow_auto=False, allow_swap=False,
    )


def order(a):
    return VenueOrder(
        owner=a.owner, binding=a.binding, request_id=uuid4(), venue_order_id="41",
        fields={"quantity": "2", "price": "100"}, status="open", filled="0",
        revision=10, review_revision=8, busy_until=0,
    )


def test_execution_receipt_aliases_use_the_shared_validation_rules():
    from fd_paper_trading.paper_exchange import execution, order_receipts

    assert execution.TERMINAL is order_receipts.TERMINAL
    assert execution.merge_receipt is order_receipts.merge_receipt


def test_read_only_directory_tracks_only_the_current_owners_identity_and_reader_availability(configure, monkeypatch):
    owner = uuid4()
    first = entry(owner, id="desk", site="us", write_env="FD_FIXTURE_WRITER")
    other = entry(uuid4(), id="desk", uid="2222", read_env="FD_FIXTURE_OTHER")
    configure(first, other)
    active, = accounts(owner)
    assert bindings(owner) == [(active.binding, "okx", Site.US, "desk", True)]
    assert not bindings(uuid4())
    monkeypatch.delenv("FD_FIXTURE_READER_KEY")
    assert bindings(owner) == [(active.binding, "okx", Site.US, "desk", False)]
    # A duplicate external identity under a different owner invalidates both views.
    configure(first, dict(other, uid=first["uid"]))
    for lookup in (bindings, accounts):
        with pytest.raises(VenueError, match="configuration"):
            lookup(owner)


async def test_relock_only_allows_a_halted_worker_to_manage_a_frozen_account(monkeypatch):
    a, db = account(), AsyncMock(spec=AsyncSession)
    state = SimpleNamespace(exchange_runtime=SimpleNamespace(leader=True), exchange_instance=uuid4())
    monkeypatch.setattr(access, "locked_user", AsyncMock(return_value=SimpleNamespace(is_active=False)))
    monkeypatch.setattr(venue_control, "accounts", lambda uid: [a])
    db.get.return_value = Control(owner=a.owner, binding=a.binding, halted=True)
    await venue_control.relock(db, state, a, None, managing=True)
    for session, managing in ((uuid4(), True), (None, False)):
        with pytest.raises(VenueError, match="disabled"):
            await venue_control.relock(db, state, a, session, managing=managing)
    db.get.return_value.halted = False
    with pytest.raises(VenueError, match="disabled"):
        await venue_control.relock(db, state, a, None, managing=True)
    db.commit.assert_not_awaited()


async def test_same_receipt_renews_the_worker_fence_without_invalidating_an_open_review():
    a, db = account(), AsyncMock(spec=AsyncSession)
    row = order(a)
    db.scalar.return_value = "fetch"
    attempts = venue_lifecycle.stage(db, a, "fetch", (row,))
    assert row.revision == 11 and row.terms_version == 8
    error = await venue_lifecycle.settle(db, a, "fetch", attempts, reply=Snapshot("open", "41", "0.00"),
                                         error=None, sent=True)
    assert error is None and not row.busy_until and row.terms_version == 8
    assert not any(isinstance(call.args[0], OrderChange) for call in db.add.call_args_list)
    assert not db.execute.await_args.args[1]["changed"]
    db.get.assert_not_awaited()
    db.commit.assert_not_awaited()


async def test_oco_sibling_revision_change_prevents_settling_either_leg():
    a, db = account(), AsyncMock(spec=AsyncSession)
    first, second = order(a), order(a)
    attempts = venue_lifecycle.stage(db, a, "cancel", (first, second))
    second.revision += 1
    with pytest.raises(VenueError, match="conflict"):
        await venue_lifecycle.settle(db, a, "cancel", attempts, reply=None, error=VenueError("disabled"), sent=False)
    assert all(row.status == "cancel_pending" and row.busy_until for row in (first, second))
    assert db.refresh.await_count == 2
    db.execute.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("sent", [False, True])
async def test_amendment_local_refusal_and_lost_reply_have_distinct_durable_outcomes(sent):
    a, db = account(), AsyncMock(spec=AsyncSession)
    row = order(a)
    change = Amendment(owner=a.owner, request_id=uuid4(), target=row.request_id, status="pending",
                       previous=row.fields, proposed={"quantity": "1", "price": "99"})
    row.routing = {"pending": dict(change.proposed, request_id=str(change.request_id))}
    db.get.return_value = change
    db.scalar.return_value = "amend_intent"
    attempts = venue_lifecycle.stage(db, a, "amend", (row,))
    error = await venue_lifecycle.settle(db, a, "amend", attempts, reply=None, sent=sent,
                                         error=VenueError("unavailable" if sent else "disabled"))
    assert row.fields == change.previous
    if not sent:
        assert error.code == "disabled" and row.status == "open" and row.routing is None
        assert change.status == "not_sent"
    else:
        assert error.code == "unconfirmed" and row.status == "unknown" and row.routing["pending"]
        assert change.status == "pending"
        # The next read observes the amended terms and a fill in one receipt.
        snapshot = VenueSnapshot(data={"matched": True, "ledger": {"days": 1}})
        db.get.side_effect = [change, snapshot]
        attempts = venue_lifecycle.stage(db, a, "fetch", (row,))
        reply = LimitReport(Snapshot("filled", "41", "1"), price="99.00", quantity="1.0")
        error = await venue_lifecycle.settle(db, a, "fetch", attempts, reply=reply, error=None, sent=True)
        assert error is None and row.status == "filled" and change.status == "confirmed"
        assert row.fields == change.proposed and row.routing == {"amended": True, "original": change.previous}
        assert snapshot_view(a, snapshot)["changes"] == ["resync_fill"]
        assert db.execute.await_args.args[1]["confirmed"]
    db.commit.assert_not_awaited()


def test_live_stream_status_cannot_cross_owner_key_generation_or_environment():
    a = account()
    runtime = SimpleNamespace(leader=True)
    runtime.streams = Streams(runtime)
    state = SimpleNamespace(exchange_runtime=runtime)
    source = Source.live(a)
    runtime.streams.workers[source.subscription] = SimpleNamespace(
        status=lambda: {"phase": "live"}, task=SimpleNamespace(done=lambda: False),
    )
    assert live_status(state, a)["phase"] == "live"
    assert runtime.streams.status(source) == live_status(state, a)
    for replacement in (dict(owner=uuid4()), dict(key_id=lambda: "next"), dict(binding="other")):
        other = SimpleNamespace(**(vars(a) | replacement))
        with pytest.raises(VenueError, match="stale"):
            venue_control.require_fresh_stream(state, other)
    conn = SimpleNamespace(binding=a.binding, private_stream=True,
                           client=SimpleNamespace(adapter=Adapter("okx", Site.GLOBAL, True), stream_key=a.key_id))
    assert sandbox_status(state, a.owner, conn)["phase"] == "stopped"
    runtime.leader = False
    assert live_status(state, a)["phase"] == "stopped"
    assert runtime.streams.status(source)["phase"] == "stopped"


def test_both_native_legs_apply_the_same_instrument_tick_and_capabilities():
    instrument = dict(instId="BTC-USDT", instType="SPOT", baseCcy="BTC", quoteCcy="USDT", state="live",
                      tickSz="0.25", lotSz="0.1", minSz="0.1")
    fields = dict(product="spot", margin_mode="cash", reduce_only=False, side="SELL", quantity="1", price="102",
                  native=dict(kind="oco", trigger="101", stop_trigger="99", stop_price="98"))
    spec = spot_rules(instrument, "BTCUSDT", False, adapter=Adapter("okx", Site.GLOBAL, False))
    spec["mark_price"] = "100"
    assert venue_native.validate(fields, spec) == Decimal("102")
    fields["native"]["stop_price"] = "98.10"
    with pytest.raises(VenueError, match="invalid"):
        venue_native.validate(fields, spec)
    demo = spot_rules(instrument, "BTCUSDT", False, adapter=Adapter("okx", Site.GLOBAL, True))
    assert "native" not in demo
