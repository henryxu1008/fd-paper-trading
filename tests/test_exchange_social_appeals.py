"""Community case privacy, review independence and retained evidence on disposable PostgreSQL."""
import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from fd_paper_trading.paper_exchange import migrate
from fd_paper_trading.paper_exchange.access import AdminAudit
from fd_paper_trading.paper_exchange.social_models import Appeal
from test_exchange_governance import delegate
from test_exchange_security import PASSWORD, api_token
from test_exchange_social import ROOT, operator, read, start, write
from test_exchange_strategies import publish
from test_paper_exchange import BASE, command, user, venue, wallet

HIDE = dict(action="hide", password=PASSWORD, policy="misleading", reason="Internal review notes")
RESTORE = dict(action="restore", password=PASSWORD, reason="The original post gave enough context")
APPEAL = "I supplied the full sample period"


async def flag(v, item, reporter):
    return (await write(v, f"/items/{item}/report", auth=reporter, reason="Private report"))["id"]


async def hide(v, item, admin):
    selected = await flag(v, item, await user(v.client))
    await write(v, f"/reports/{selected}/resolve", auth=admin, **HIDE)
    return selected


async def test_private_case_independent_moderator_and_confirmed_audit(venue):
    v = venue
    admin = await operator(v)
    moderator = await delegate(v, admin, "moderator")
    author, reporter, stranger = [await user(v.client) for _ in range(3)]
    item = await start(v, auth=author)
    selected = await flag(v, item, reporter)
    sibling = await flag(v, item, stranger)
    decide = f"/reports/{selected}/resolve"
    appeal = f"/cases/{selected}/appeal"
    review = f"/appeals/{selected}/resolve"
    await write(v, decide, auth=admin, status=422, **(HIDE | {"policy": "private notes"}))
    await write(v, decide, auth=admin, **HIDE)
    assert not (await read(v, "/cases", auth=reporter))["items"]
    assert not (await read(v, "/my-reports", auth=author))["items"]
    case, = (await read(v, "/cases", auth=author))["items"]
    assert case["status"] == "hidden" and case["policy"] == "misleading" and case["id"] == selected
    assert not {"notes", "user_id", "author", "reporter", "actor"} & case.keys()
    assert "Private report" not in str(case) and HIDE["reason"] not in str(case)
    for path in ("/cases", "/my-reports", "/appeals"):
        assert (await v.client.get(ROOT + path)).status_code == 401
    token = await api_token(v, author)
    await read(v, "/cases", auth=token, status=403)
    await write(v, appeal, auth=token, status=403, reason=APPEAL)
    await read(v, "/appeals", auth=stranger, status=403)
    await write(v, appeal, auth=stranger, status=404, reason=APPEAL)
    await write(v, f"/cases/{sibling}/appeal", auth=author, status=404, reason=APPEAL)
    await write(v, appeal, auth=author, status=400, reason="   ")
    await write(v, review, auth=moderator, status=409, **RESTORE)

    request = dict(reason=APPEAL, request_id=str(uuid4()))
    results = await asyncio.gather(*(write(v, appeal, auth=author, **request) for _ in range(2)))
    assert {r["replayed"] for r in results} == {False, True}
    await write(v, appeal, auth=author, status=409, reason=APPEAL)
    await write(v, appeal, auth=author, status=409, **(request | {"reason": "Changed reason"}))
    assert not (await read(v, "/appeals", auth=admin))["items"][0]["can_review"]
    pending, = (await read(v, "/appeals", auth=moderator))["items"]
    assert pending["can_review"] and pending["reason"] == APPEAL and pending["notes"] == HIDE["reason"]
    assert "Private report" not in str(pending) and "@" not in str(pending)
    await write(v, review, auth=admin, status=403, **RESTORE)
    await write(v, review, auth=author, status=403, **RESTORE)
    await write(v, review, auth=moderator, status=403, **(RESTORE | {"password": "invalid"}))
    assert not (await read(v, auth=stranger))["items"]
    decision = dict(**RESTORE, request_id=str(uuid4()))
    await write(v, review, auth=moderator, **decision)
    assert (await write(v, review, auth=moderator, **decision))["replayed"]
    assert not (await read(v, "/appeals", auth=moderator))["items"]
    outcome, = (await read(v, "/cases", auth=author))["items"]
    assert outcome["status"] == "restored" and outcome["response"] == RESTORE["reason"]
    assert outcome["hidden_at"] <= outcome["appealed_at"] <= outcome["reviewed_at"]
    assert HIDE["reason"] not in str(outcome)
    assert (await read(v, auth=stranger))["items"][0]["id"] == item
    receipt, = (await read(v, "/my-reports", auth=reporter))["items"]
    assert receipt["id"] == selected and receipt["status"] == "hidden" and receipt["reason"] == "Private report"
    assert not {"text", "decision", "response", "author", "notes"} & receipt.keys()
    log = await v.client.get(BASE + "/admin/audit?action=social_restore", headers=admin)
    audit, = log.json()["items"]
    assert audit["target"] == f"social/{item}/report/{selected}/appeal"
    assert audit["actor"] == (await wallet(v, moderator))["user"]["email"]
    assert APPEAL not in json.dumps(audit) and PASSWORD not in json.dumps(audit)

    # A later hide on the same item is a separate case. Replaying an old
    # decision cannot remove that new restriction.
    second = await hide(v, item, admin)
    assert second != selected
    assert (await write(v, review, auth=moderator, **decision))["replayed"]
    assert not (await read(v, auth=stranger))["items"]
    assert [r["status"] for r in (await read(v, "/cases", auth=author))["items"]] == ["hidden", "restored"]


async def test_authors_and_sibling_reporters_cannot_moderate_or_review(venue):
    v = venue
    author, reporter, admin, reviewer = [await operator(v) for _ in range(4)]
    item = await start(v, auth=author)
    await flag(v, item, reporter)
    selected = await flag(v, item, v.auth)
    for actor in (author, reporter):
        assert not (await read(v, "/reports", auth=actor))["items"]
        await write(v, f"/reports/{selected}/resolve", auth=actor, status=403, **HIDE)
    await write(v, f"/reports/{selected}/resolve", auth=admin, **HIDE)
    await write(v, f"/cases/{selected}/appeal", auth=author, reason=APPEAL)
    review = f"/appeals/{selected}/resolve"
    for actor in (author, reporter):
        assert not (await read(v, "/appeals", auth=actor))["items"]
        assert not (await read(v, "/reports", auth=actor, view="closed"))["items"]
        await write(v, review, auth=actor, status=403, **RESTORE)
    await write(v, review, auth=reviewer, **(RESTORE | {"action": "uphold", "reason": "Period incomplete"}))
    await write(v, review, auth=reviewer, status=409, **RESTORE)
    closed, = (await read(v, "/appeals", view="closed", auth=admin))["items"]
    assert closed["status"] == "upheld" and not closed["can_review"]
    assert not (await read(v))["items"]


async def test_competing_reviewers_make_one_final_decision(venue):
    v = venue
    case = await hide(v, await start(v), await operator(v))
    await write(v, f"/cases/{case}/appeal", reason=APPEAL)
    actors = [await operator(v) for _ in range(2)]
    replies = await asyncio.gather(*(
        v.client.post(ROOT + f"/appeals/{case}/resolve", headers=auth, json={
            **RESTORE, "action": action, "request_id": str(uuid4()),
        }) for auth, action in zip(actors, ("restore", "uphold"), strict=True)
    ))
    assert sorted(r.status_code for r in replies) == [200, 409]
    restored = replies[0].status_code == 200
    assert bool((await read(v))["items"]) == restored
    async with v.app.state.db.session_factory() as db:
        audit, = (await db.scalars(select(AdminAudit).where(
            AdminAudit.action.in_(("social_restore", "social_uphold")),
        ))).all()
        assert audit.id == (await db.get(Appeal, case)).review_id
        assert audit.action == ("social_restore" if restored else "social_uphold")


@pytest.mark.parametrize("withdraw", ["item", "parent", "strategy"])
async def test_restore_does_not_override_withdrawn_consent(venue, withdraw):
    v = venue
    reviewer, admin = await operator(v), await operator(v)
    if withdraw == "strategy":
        plan, publication, _ = await publish(v)
        root = await start(v, publication_id=publication)
    else:
        root = await start(v)
    item = root
    thread = f"/posts/{root}/comments"
    if withdraw == "parent":
        item = (await write(v, thread, consent=True, text="Visible only with parent"))["id"]
    case = await hide(v, item, admin)
    await write(v, f"/cases/{case}/appeal", reason=APPEAL)
    if withdraw == "strategy":
        await command(v, f"/strategies/{plan}/unpublish")
    else:
        await write(v, f"/items/{root}/withdraw")
    await write(v, f"/appeals/{case}/resolve", auth=reviewer, **RESTORE)
    assert not (await read(v, auth=reviewer))["items"]
    await read(v, thread, auth=reviewer, status=404)


async def test_pre_appeals_upgrade_backfills_only_the_selected_report_and_preserves_history(venue):
    v = venue
    db = v.app.state.db
    admin, reviewer = await operator(v), await operator(v)
    item = await start(v)
    selected = await flag(v, item, await user(v.client))
    await flag(v, item, await user(v.client))
    await write(v, f"/reports/{selected}/resolve", auth=admin, **HIDE)
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_751_feed")
        # Reproduce pre-V8.3 data without create_all, then upgrade standalone.
        await conn.execute(text("DROP TABLE exchange_social_appeals"))
        await migrate.migrate(conn, db.exchange_source)
        assert await conn.scalar(text(f"SELECT {migrate.HEALTHY_SCHEMA}"))
    case, = (await read(v, "/cases"))["items"]
    assert case["id"] == selected and case["policy"] == "other" and HIDE["reason"] not in str(case)
    await write(v, f"/cases/{selected}/appeal", reason=APPEAL)
    for status in ("pending", "restored"):
        async with db.engine.begin() as conn:
            await migrate.rollback(conn, db.exchange_source, "venue_751_feed")
            await migrate.migrate(conn, db.exchange_source)
            await migrate.migrate(conn, db.exchange_source)
        case, = (await read(v, "/cases"))["items"]
        assert case["status"] == status and case["reason"] == APPEAL
        if status == "pending":
            await write(v, f"/appeals/{selected}/resolve", auth=reviewer, **RESTORE)
    assert case["response"] == RESTORE["reason"] and len((await read(v))["items"]) == 1

    # During rollback an old binary can hide the same item again. It has
    # no knowledge of the restored case and writes only the legacy rows.
    other = await flag(v, item, await user(v.client))
    async with db.engine.begin() as conn:
        await migrate.rollback(conn, db.exchange_source, "venue_751_feed")
        await conn.execute(text("UPDATE exchange_social_items SET hidden=TRUE WHERE id=:id"), {"id": item})
        await conn.execute(text("""
            UPDATE exchange_social_reports SET status='hidden', decision='Older client', decided_at=1
            WHERE id=:id
        """), {"id": other})
        await conn.execute(text("""
            INSERT INTO exchange_audit (request_id, actor, action, target, reason, time)
            VALUES (gen_random_uuid(), 'prior@example.invalid', 'social_hide', :target, 'Older client', 1)
        """), {"target": f"social/{item}/report/{other}"})
        await migrate.migrate(conn, db.exchange_source)
    new, retained = (await read(v, "/cases"))["items"]
    assert new["id"] == other and new["status"] == "hidden" and new["policy"] == "other"
    assert retained == case
