"""Moderation cases and role-specific projections for the local community."""

from sqlalchemy import select, update
from sqlalchemy.orm import aliased

from ..errors import APIError
from .access import AdminAudit, now
from .social_common import message, missing, page
from .social_models import Appeal, Item, Profile, Report


def _independent(uid):
    # Check every report on the item, including siblings closed by one hide.
    # A reviewer cannot switch to another report to decide their own case.
    report = aliased(Report)
    reported = select(report.id).where(report.item_id == Item.id, report.user_id == uid).exists()
    return (Item.user_id != uid) & ~reported


def _kind(item):
    return "comment" if item.post_id else "post"


async def reports(db, actor, view, before):
    query = select(Report, Item, Profile.alias).join(
        Item, Item.id == Report.item_id,
    ).join(Profile, Profile.user_id == Item.user_id).where(
        _independent(actor.id),
        Report.status == "open" if view == "open" else Report.status != "open",
    )
    rows, cursor = await page(db, query, Report.id, before)
    return {"before": cursor, "items": [
        dict(id=r.id, item_id=item.id, kind=_kind(item), author=alias,
             text=item.text, reason=r.reason, created_at=r.created_at, status=r.status,
             decision=r.decision, decided_at=r.decided_at) for r, item, alias in rows
    ]}


async def my_reports(db, uid, before):
    # Reporting never grants continued access to withdrawn content, the
    # author's appeal, other reports or private moderation notes.
    query = select(Report, Item.post_id).join(Item, Item.id == Report.item_id).where(Report.user_id == uid)
    rows, cursor = await page(db, query, Report.id, before)
    return {"before": cursor, "items": [
        dict(id=r.id, item_id=r.item_id, kind="comment" if post else "post", reason=r.reason,
             created_at=r.created_at, status=r.status, decided_at=r.decided_at) for r, post in rows
    ]}


async def cases(db, actor, before, *, review_view=None):
    # The author sees the policy and the response to their appeal. The
    # original free-text notes and both staff identities stay private.
    hide, review = aliased(AdminAudit), aliased(AdminAudit)
    query = select(Appeal, Item, hide.time.label("hidden_at"), review.time.label("reviewed_at"),
                   review.reason.label("response")).join(Item, Item.id == Appeal.item_id).join(
        hide, hide.id == Appeal.hide_id,
    ).outerjoin(review, review.id == Appeal.review_id)
    if review_view is None:
        query = query.where(Item.user_id == actor.id)
    else:
        eligible = hide.actor != actor.email
        query = query.add_columns(hide.reason.label("notes"), eligible.label("eligible")).where(
            _independent(actor.id),
            Appeal.status == "pending" if review_view == "open" else Appeal.status.in_(("upheld", "restored")),
        )
    rows, cursor = await page(db, query, Appeal.id, before)
    items = []
    for row in rows:
        case, item = row[:2]
        result = dict(id=case.id, item_id=item.id, kind=_kind(item), text=item.text, withdrawn=item.withdrawn,
                      status=case.status, policy=case.policy, hidden_at=row.hidden_at, reason=case.reason,
                      appealed_at=case.appealed_at, reviewed_at=row.reviewed_at, response=row.response)
        if review_view is not None:
            result.update(notes=row.notes, can_review=row.eligible and case.status == "pending")
        items.append(result)
    return {"before": cursor, "items": items}


async def _audit(db, actor, request_id, target, data):
    if await db.scalar(select(AdminAudit.id).where(
        AdminAudit.actor == actor.email, AdminAudit.request_id == request_id,
    )):
        raise APIError("idempotency_conflict", "This operation id is already in use", 409)
    audit = AdminAudit(actor=actor.email, target=target, request_id=request_id, action="social_" + data["action"],
                       reason=message(data["reason"], 3))
    db.add(audit)
    await db.flush()
    return audit


async def _lock(db, model, ident, owner=None):
    # Reports, appeals, withdrawals and review decisions all serialize on
    # the content row. Read the case in a fresh statement after acquiring it.
    query = select(Item).join(model, model.item_id == Item.id).where(model.id == ident)
    if owner is not None:
        query = query.where(Item.user_id == owner)
    item = await db.scalar(query.with_for_update(of=Item))
    if not item:
        missing()
    return item


async def _require_independent(db, actor, item, *, original=None):
    if original == actor.email or not await db.scalar(select(_independent(actor.id)).where(Item.id == item.id)):
        raise APIError("review_conflict", "A different moderator must review this case", 403)


async def resolve(db, actor, request_id, report_id, data):
    item = await _lock(db, Report, report_id)
    report = await db.get(Report, report_id)
    if report.status != "open":
        raise APIError("report_closed", "Another moderator has reviewed this report", 409)
    await _require_independent(db, actor, item)
    audit = await _audit(db, actor, request_id, f"social/{item.id}/report/{report_id}", data)
    if data["action"] == "hide":
        item.hidden = True
        await db.execute(update(Report).where(
            Report.item_id == item.id, Report.status == "open",
        ).values(status="hidden", decision=audit.reason, decided_at=audit.time))
        db.add(Appeal(id=report_id, item_id=item.id, hide_id=audit.id, policy=data.get("policy", "other")))
    else:
        report.status, report.decision, report.decided_at = "dismissed", audit.reason, audit.time


async def appeal(db, uid, case_id, reason):
    await _lock(db, Appeal, case_id, owner=uid)
    case = await db.get(Appeal, case_id)
    if case.status != "hidden":
        raise APIError("appeal_closed", "This decision has already been appealed", 409)
    case.reason, case.appealed_at, case.status = message(reason, 3), now(), "pending"


async def review(db, actor, request_id, case_id, data):
    item = await _lock(db, Appeal, case_id)
    case = await db.get(Appeal, case_id)
    if case.status != "pending":
        raise APIError("appeal_closed", "There is no pending appeal on this decision", 409)
    original = await db.get(AdminAudit, case.hide_id)
    await _require_independent(db, actor, item, original=original.actor)
    audit = await _audit(db, actor, request_id, f"social/{item.id}/report/{case_id}/appeal", data)
    case.review_id = audit.id
    case.status = "restored" if data["action"] == "restore" else "upheld"
    if case.status == "restored":
        # Clearance only removes this moderation gate. Consent, parent and
        # strategy publication checks still govern all public projections.
        item.hidden = False
