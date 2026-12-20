"""Exercise the restored-order gate with stubbed responses, never an exchange."""
from uuid import uuid4

import pytest
from sqlalchemy import text

from fd_paper_trading.paper_exchange import migrate, venue_plans
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from test_exchange_venue_execution import (
    PASSWORD, PATH, YES, account, armed, configure, desk, page, post, rehearse, ticket, user, venue,
)


async def simulate_restore(v):
    order = ticket()
    await post(v, "orders", order)
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text("UPDATE exchange_venue_controls SET permit=NULL WHERE owner=:uid"), {"uid": v.uid})
        await db.execute(text("""
            INSERT INTO exchange_work.recovery
            SELECT o.owner, o.binding, gen_random_uuid(), 1, ARRAY[o.request_id], s.revision
            FROM exchange_venue_orders o JOIN exchange_venue_snapshots s
              ON o.owner=s.user_id AND o.binding=s.binding WHERE o.owner=:uid
        """), {"uid": v.uid})
    return "orders/" + order["request_id"]


def confirmation(row):
    gate = row["recovery"]
    return dict(PASSWORD, recovery_id=gate["recovery_id"], snapshot_revision=gate["snapshot_revision"],
                review_id=row["review_id"], reviewed=True)


async def test_gate_requires_each_receipt_then_fresh_statement_and_exact_interactive_review(armed):
    v = armed
    path = await simulate_restore(v)
    row = await desk(v)
    assert not row["armed"] and not row["writable"] and row["recovery"]["pending"] == 1
    await post(v, "arm", YES, 409)
    await post(v, "recovery", confirmation(row), 409)
    other = await user(v.client)
    assert not (await page(v, other))["accounts"]
    await post(v, "recovery", confirmation(row), 404, auth=other)
    with pytest.raises(RuntimeError, match="pending recovery"):
        async with v.state.db.engine.begin() as connection:
            await migrate.migrate(connection, v.state.db.exchange_source, migrate.BASE)
    report = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert report.json()["accounts"][0]["recovery_pending"]
    assert row["recovery"]["recovery_id"] not in report.text
    await post(v, "sync")
    v.client_stub.fetch.side_effect = VenueError("unavailable")
    await post(v, path + "/refresh", expected=409)
    assert (await desk(v))["recovery"]["pending"] == 1
    v.client_stub.fetch.side_effect = None
    v.client_stub.fetch.return_value = Snapshot("open", "42", "0")
    await post(v, path + "/refresh")
    receipt = await desk(v)
    assert receipt["recovery"]["orders_verified"] and not receipt["recovery"]["funds_verified"]
    await post(v, "recovery", confirmation(receipt), 409)
    await post(v, "sync")
    await post(v, path + "/refresh")  # unchanged poll must not invalidate a later sync
    checked = await desk(v)
    assert checked["recovery"]["can_confirm"]
    assert not checked["writable"]
    await post(v, "recovery", confirmation(receipt), 409)
    data = confirmation(checked)
    await post(v, "recovery", dict(data, recovery_id=str(uuid4())), 409)
    await post(v, "recovery", dict(data, reviewed=False), 409)
    await post(v, "recovery", dict(data, current_password="incorrect"), 403)
    await post(v, "recovery", data)
    await post(v, "recovery", data, 409)
    final = await desk(v)
    assert "recovery" not in final and not final["armed"]
    assert any(log["action"] == "restore_review" for log in final["audit"])
    v.client_stub.place.assert_awaited_once()
    v.client_stub.cancel.assert_not_awaited()
    await post(v, "arm", YES)
    assert (await desk(v))["armed"]


async def test_restored_halt_never_replays_writes_and_cancel_pending_cannot_release_hold(armed):
    v = armed
    path = await simulate_restore(v)
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text("UPDATE exchange_venue_controls SET halted=TRUE WHERE owner=:uid"), {"uid": v.uid})
    await venue_plans.sweep(v.state)
    v.client_stub.cancel.assert_not_awaited()
    await post(v, path + "/cancel", PASSWORD)
    await post(v, "sync")
    assert (await desk(v))["recovery"]["pending"] == 1
    await post(v, path + "/refresh")
    await post(v, "sync")
    await post(v, "recovery", confirmation(await desk(v)))
    assert (await desk(v))["halted"]
    v.client_stub.cancel.assert_awaited_once()
    v.client_stub.place.assert_awaited_once()


async def test_leadership_change_during_permission_check_never_mints_an_approval(account):
    v = account
    await rehearse(v)
    await post(v, "sync")

    async def switched(**kwargs):
        v.state.exchange_runtime.lease = uuid4()
        return "123456789"

    v.client_stub.identity.side_effect = switched
    await post(v, "arm", YES, 409)
    assert not (await desk(v))["armed"]
    await post(v, "check-keys", dict(PASSWORD, review_id=(await desk(v))["review_id"]), 409)
    row = await desk(v)
    assert not row["keys_checked_at"] and not row["armed"]
    v.client_stub.place.assert_not_awaited()
