"""Exercise the restored-order gate with stubbed responses, never an exchange."""
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from fd_paper_trading.paper_exchange import migrate, restore_seal, venue_accounts, venue_plans
from fd_paper_trading.paper_exchange.sandbox import Snapshot
from fd_paper_trading.paper_exchange.venue_client import VenueError
from test_exchange_venue_accounts import entry, event
from test_exchange_venue_execution import (
    PASSWORD, PATH, YES, account, armed, configure, desk, page, post, rehearse, ticket, user, venue,
)


@pytest.fixture
async def restored(account, monkeypatch):
    # Run the actual staged restore SQL, including its queue cleanup, inside
    # a rollback-only outer transaction. HTTP commits release savepoints.
    db = account.state.db
    async with db.engine.connect() as conn:
        transaction = await conn.begin()
        factory = async_sessionmaker(conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(db, "session_factory", factory)
        try:
            yield account
        finally:
            await transaction.rollback()


async def archive(v, body, status=200, auth=None):
    response = await v.client.post(PATH + "/recovery/archive", headers=auth or v.auth, json=body)
    assert response.status_code == status, response.text


async def test_removed_readonly_binding_needs_its_own_audited_recovery_review(restored, configure):
    v = restored
    old = entry(v.uid, id="desk", uid="987654321", read_env="FD_FIXTURE_OTHER")
    current = entry(v.uid, id="desk", max_order="100", max_daily="150", write_env="FD_FIXTURE_WRITER")
    configure(old)
    binding = venue_accounts.accounts(v.uid)[0].binding
    v.client_stub.identity.return_value = "987654321"
    await post(v, "sync")
    configure(current)
    v.client_stub.identity.return_value = "123456789"
    await rehearse(v)
    await post(v, "sync")
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text(restore_seal.SEAL))
    await post(v, "sync")
    await post(v, "recovery", confirmation(await desk(v)))
    await post(v, "arm", YES)
    data = await page(v)
    [item] = data["detached"]
    assert item["can_archive"] and not item["pending"] and not item["missing_orders"]
    assert (item["alias"], item["venue"], item["site"]) == ("desk", "okx", "global")
    assert binding not in str(data) and "987654321" not in str(data)
    assert data["risk"]["reasons"] == ["recovery"] and not data["accounts"][0]["writable"]
    await post(v, "orders", ticket(), 409)
    report = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert report.json()["detached_pending"] == 1
    assert item["recovery_id"] not in report.text and binding not in report.text

    payload = dict(PASSWORD, reviewed=True, recovery_id=item["recovery_id"], snapshot_revision=item["snapshot_revision"])
    other = await user(v.client)
    assert not (await page(v, other))["detached"]
    await archive(v, payload, 409, auth=other)
    await archive(v, dict(payload, current_password="incorrect"), 403)
    await archive(v, dict(payload, snapshot_revision=0), 409)
    await archive(v, dict(payload, reviewed=False), 409)
    configure(current, dict(old, id="retired"))
    assert not (await page(v))["detached"]
    await archive(v, payload, 409)
    configure(current)
    v.client_stub.reset_mock()
    await archive(v, payload)
    await archive(v, payload, 409)
    data = await page(v)
    assert not data["detached"] and not data["risk"]["reasons"] and data["accounts"][0]["writable"]
    v.client_stub.read.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()
    await post(v, "orders", ticket())
    v.client_stub.place.assert_awaited_once()
    configure(current, dict(old, id="retired"))
    rebound = (await page(v))["accounts"][1]
    assert rebound["changes"] == ["restore_required"] and not rebound["matched"] and not rebound["armed"]
    assert [a["action"] for a in rebound["audit"]].count("restore_archive") == 1


@pytest.mark.parametrize("reason", ["missing", "import", "incomplete", "pending", "legacy", "position"])
async def test_removed_binding_with_execution_evidence_or_unknown_funds_requires_rebind(restored, configure, reason):
    v = restored
    config = entry(v.uid, id="desk")
    if reason == "pending":
        config.update(write_env="FD_FIXTURE_WRITER", max_order="100", max_daily="150")
        await rehearse(v)
    configure(config)
    if reason == "import":
        v.client_stub.read.return_value["events"] = [event("order", status="open")]
    elif reason == "incomplete":
        v.client_stub.read.return_value["complete"] = False
    elif reason == "position":
        from test_exchange_venue_accounts import snapshot
        v.client_stub.read.return_value["positions"] = snapshot()["positions"]
    await post(v, "sync")
    if reason == "pending":
        await post(v, "arm", YES)
        await post(v, "orders", ticket())
    configure()
    async with v.state.db.session_factory.begin() as db:
        if reason == "legacy":
            await db.execute(text("UPDATE exchange_venue_snapshots SET data=data-'restore_profile' WHERE user_id=:id"),
                             {"id": v.uid})
        await db.execute(text(restore_seal.SEAL))
        if reason == "missing":
            await db.execute(text("UPDATE exchange_work.recovery SET missing_orders=1 WHERE owner=:id"), {"id": v.uid})
    state = await page(v)
    [item] = state["detached"]
    assert not item["can_archive"] and "recovery" in state["risk"]["reasons"]
    assert item["pending"] == int(reason == "pending") and item["missing_orders"] == int(reason == "missing")
    await archive(v, dict(PASSWORD, reviewed=True, recovery_id=item["recovery_id"],
                          snapshot_revision=item["snapshot_revision"]), 409)
    configure(dict(config, id="renamed"))
    rebound = await page(v)
    assert not rebound["detached"]
    assert rebound["accounts"][0]["recovery"]["recovery_id"] == item["recovery_id"]
    assert "recovery" in rebound["risk"]["reasons"]


async def test_missing_only_hold_needs_each_reference_against_the_current_snapshot(account):
    v = account
    await post(v, "sync")
    requests = sorted(str(uuid4()) for _ in range(2))
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text(restore_seal.SEAL))
        await db.execute(text("UPDATE exchange_work.recovery SET missing_orders=2"))
        for rid in requests:
            await db.execute(text("""
                INSERT INTO exchange_work.recovery_gaps(owner,binding,recovery_id,request_id)
                SELECT owner,binding,recovery_id,:rid FROM exchange_work.recovery
            """), {"rid": rid})
    row = await desk(v)
    gate = row["recovery"]
    assert gate["restored_orders_verified"] and not gate["orders_verified"]
    assert not gate["can_confirm"] and gate["gap_requests"] == requests
    assert not next(x["passed"] for x in row["checks"] if x["id"] == "orders_checked")

    def record(item, request_id):
        return dict(confirmation(item), request_id=request_id, evidence_ref="CASE-105", outcome="canceled")

    await post(v, "recovery/gap", record(row, requests[0]), 409)
    await post(v, "sync")
    row = await desk(v)
    assert row["recovery"]["funds_verified"] and not row["recovery"]["orders_verified"]
    await post(v, "recovery", confirmation(row), 409)
    await post(v, "recovery/gap", record(row, str(uuid4())), 409)
    await post(v, "recovery/gap", dict(record(row, requests[0]), evidence_ref=""), 422)
    await post(v, "recovery/gap", record(row, requests[0]))
    await post(v, "recovery/gap", record(row, requests[0]), 409)
    partial = await desk(v)
    assert not partial["recovery"]["orders_verified"]
    assert partial["recovery"]["gap_requests"] == requests[1:]
    assert partial["recovery"]["reviewed_gaps"] == 1
    await post(v, "sync")
    await post(v, "recovery/gap", record(partial, requests[1]), 409)
    fresh = await desk(v)
    assert fresh["recovery"]["gap_requests"] == requests
    for rid in requests:
        await post(v, "recovery/gap", record(fresh, rid))
    done = await desk(v)
    assert done["recovery"]["can_confirm"] and done["recovery"]["orders_verified"]
    assert "CASE-105" not in str(done)
    # A repeated restore keeps only the identifiers. Previously approved
    # evidence must not be credited to this new recovery or its snapshot.
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text(restore_seal.SEAL))
    again = await desk(v)
    assert again["recovery"]["recovery_id"] != done["recovery"]["recovery_id"]
    assert again["recovery"]["gap_requests"] == requests and again["recovery"]["reviewed_gaps"] == 0
    assert not again["recovery"]["funds_verified"] and not again["recovery"]["can_confirm"]
    await post(v, "recovery", confirmation(done), 409)
    await post(v, "sync")
    again = await desk(v)
    for rid in requests:
        await post(v, "recovery/gap", record(again, rid))
    await post(v, "recovery", confirmation(again))
    final = await desk(v)
    assert "recovery" not in final and not final["armed"] and not final["orders"]
    v.client_stub.place.assert_not_awaited()
    v.client_stub.cancel.assert_not_awaited()
    v.client_stub.fetch.assert_not_awaited()


async def test_legacy_count_only_hold_never_infers_missing_orders_verified(account):
    v = account
    await post(v, "sync")
    async with v.state.db.session_factory.begin() as db:
        await db.execute(text(restore_seal.SEAL))
        await db.execute(text("UPDATE exchange_work.recovery SET missing_orders=1"))
    await post(v, "sync")
    row = await desk(v)
    assert row["recovery"]["unidentified_orders"] == 1 and not row["recovery"]["orders_verified"]
    await post(v, "recovery", confirmation(row), 409)
    with pytest.raises(RuntimeError, match="pending recovery gaps"):
        async with v.state.db.engine.begin() as conn:
            await migrate.rollback(conn, v.state.db.exchange_source, "venue_58_history")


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


@pytest.mark.exchange_replay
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


# Each simulated handover ends the original writer's lifetime. A second
# permission check on the stale instance would fail before its remote lookup.
@pytest.mark.parametrize("action", ["arm", "check-keys"])
async def test_leadership_change_during_permission_check_never_mints_an_approval(account, action):
    v = account
    await rehearse(v)
    await post(v, "sync")

    async def switched(**kwargs):
        v.state.exchange_runtime.lease = uuid4()
        return "123456789"

    v.client_stub.identity.reset_mock()
    v.client_stub.identity.side_effect = switched
    body = YES if action == "arm" else dict(PASSWORD, review_id=(await desk(v))["review_id"])
    await post(v, action, body, 409)
    v.client_stub.identity.assert_awaited()
    row = await desk(v)
    assert not row["keys_checked_at"] and not row["armed"]
    v.client_stub.place.assert_not_awaited()
