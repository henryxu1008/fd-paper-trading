"""Transactional role grants, scheduled content and opt-in practice activities."""

import hashlib
import json
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String, UniqueConstraint, delete, func, select
from sqlalchemy.orm import Mapped, mapped_column

from ..api.errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, permissions
from .access import AdminAudit
from .permissions import Assignment


class Settings(ExchangeBase):
    __tablename__ = "exchange_operations"
    __table_args__ = (CheckConstraint("id = 1"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    enrollment_open: Mapped[bool]
    claims_open: Mapped[bool]
    revision: Mapped[int] = mapped_column(BigInteger)


class Bulletin(ExchangeBase):
    __tablename__ = "exchange_bulletins"
    __table_args__ = (CheckConstraint("kind IN ('activity', 'announcement')"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(String(1000))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    published: Mapped[bool]
    revision: Mapped[int] = mapped_column(BigInteger)


class Participation(ExchangeBase):
    __tablename__ = "exchange_activity_members"
    __table_args__ = (UniqueConstraint("user_id", "request_id"),)
    activity_id: Mapped[int] = mapped_column(ForeignKey(Bulletin.id), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID]
    revision: Mapped[int] = mapped_column(BigInteger)
    joined: Mapped[int] = mapped_column(BigInteger, index=True)


async def switches(db):
    # A claim or enrollment that observed the old switch must commit before an
    # operator can close it. Multiple readers can proceed in parallel.
    return await db.get(Settings, 1, with_for_update={"read": True}, populate_existing=True)


def _check_revision(current, expected):
    if current != expected:
        raise APIError("revision_changed", "Refresh the current version before retrying", 409)


def _conflict():
    raise APIError("conflict", "The request identifier is already in use", 409)


async def _assign(db, target_id, fields):
    target = await permissions.managed_account(db, target_id)
    new_role = fields["role"]
    if not target.is_active and new_role != "member":
        raise APIError("inactive_user", "Inactive accounts cannot be promoted", 409)
    current = await permissions.current(db, target)
    _check_revision(current, fields["previous_role"])
    if current == new_role:
        raise APIError("revision_changed", "Choose a different role", 409)
    if new_role == "member":
        await db.execute(delete(Assignment).where(Assignment.user_id == target.id))
    else:
        await db.merge(Assignment(user_id=target.id, role=new_role))
    # Never promote an existing browser, API credential, or recovery code.
    await access.revoke_all(db, target.id, clear_recovery=True)
    return target.email


async def clear_assignment(db, admin, target, reason) -> bool:
    # Re-enabling login should never regrant a suspended operator's powers.
    former = await db.scalar(delete(Assignment).where(
        Assignment.user_id == target.id).returning(Assignment.role))
    if former:
        db.add(AdminAudit(actor=admin.email, target=target.email, action="set_role", reason=reason,
                          intent={"fields": {"previous_role": former, "role": "member"}}))
    return former is not None


async def _settings(db, fields):
    row = await db.get(Settings, 1, with_for_update=True)
    _check_revision(row.revision, fields["revision"])
    row.claims_open = fields["claims_open"]
    row.enrollment_open = fields["enrollment_open"]
    row.revision += 1
    return f"settings/{row.revision}"


async def _content(db, content_id, fields):
    if fields["start"] >= fields["end"]:
        raise APIError("invalid_window", "The end must follow the start", 422)
    if content_id is None:
        row = Bulletin(**fields, revision=1)
        db.add(row)
        await db.flush()
    else:
        row = await db.get(Bulletin, content_id, with_for_update=True)
        if not row or fields["kind"] != row.kind:
            raise APIError("not_found", "Unknown content", 404)
        _check_revision(row.revision, fields["revision"])
        existing = await db.scalar(select(Participation.user_id).where(Participation.activity_id == row.id).limit(1))
        for key in ("title", "body", "start", "end"):
            if existing and getattr(row, key) != fields[key]:
                raise APIError("activity_locked", "Participants have already accepted these terms", 409)
            setattr(row, key, fields[key])
        row.published = fields["published"]
        row.revision += 1
    return f"{row.kind}/{row.id}"


async def change(db, actor, data, action, key=None):
    """Recheck permission and password in the route, then commit one change with its receipt."""
    fields = data.model_dump(mode="json", exclude={"password", "reason", "request_id"})
    # Preserve request identity without retaining a duplicate of unpublished text.
    normalized = {k: v for k, v in fields.items() if k not in ("title", "body")}
    if "title" in fields:
        content = json.dumps([fields["title"], fields["body"]])
        normalized["content_digest"] = hashlib.sha256(content.encode()).hexdigest()
    intent = {"key": str(key) if key is not None else None, "fields": normalized}
    prior = await db.scalar(select(AdminAudit).where(
        AdminAudit.actor == actor.email, AdminAudit.request_id == data.request_id,
    ))
    if prior:
        if (prior.action, prior.reason, prior.intent) != (action, data.reason, intent):
            _conflict()
        audit = prior
    else:
        if action == "set_role":
            target = await _assign(db, key, fields)
        elif action == "settings":
            target = await _settings(db, fields)
        elif action in ("activity", "announcement"):
            target = await _content(db, key, fields)
        else:
            raise ValueError("Unknown operation")
        audit = AdminAudit(actor=actor.email, request_id=data.request_id, action=action,
                           target=target, reason=data.reason, intent=intent)
        db.add(audit)
        await db.commit()
    item_id = int(audit.target.split("/")[1]) if action in ("activity", "announcement") else audit.id
    return {"id": item_id, "replayed": bool(prior)}


async def listing(db, uid, now, *, kind=None, before=None):
    joined = select(Participation.user_id).where(
        Participation.activity_id == Bulletin.id, Participation.user_id == uid,
    ).exists()
    count = select(func.count()).select_from(Participation).where(
        Participation.activity_id == Bulletin.id,
    ).scalar_subquery()
    query = select(Bulletin, joined, count).order_by(Bulletin.id.desc())
    if kind:
        query = query.where(Bulletin.kind == kind, Bulletin.published, Bulletin.start <= now, Bulletin.end > now)
    if before:
        query = query.where(Bulletin.id < before)
    rows = (await db.execute(query.limit(21))).all()
    items = [dict(id=b.id, kind=b.kind, title=b.title, body=b.body, start=b.start, end=b.end,
                  published=b.published, revision=b.revision, joined=mine, participants=total)
             for b, mine, total in rows[:20]]
    return {"items": items, "before": items[-1]["id"] if len(rows) > 20 else None, "now": now}


async def portal(exchange, user):
    db, now = exchange.session, exchange.clock()
    role = await permissions.current(db, user)
    row = await db.get(Settings, 1)
    settings = dict(enrollment_open=row.enrollment_open, claims_open=row.claims_open, revision=row.revision)
    notices = await listing(db, user.id, now, kind="announcement")
    activities = await listing(db, user.id, now, kind="activity")
    return {
        "role": role, "permissions": permissions.capabilities(role), "settings": settings, "now": now,
        "announcements": notices["items"], "announcements_before": notices["before"],
        "activities": activities["items"], "activities_before": activities["before"],
    }


async def join(exchange, activity_id, data):
    db, uid = exchange.session, exchange.user_id
    prior = await db.scalar(select(Participation).where(
        Participation.user_id == uid, Participation.request_id == data.request_id,
    ))
    if prior:
        if (prior.activity_id, prior.revision) != (activity_id, data.revision):
            _conflict()
        return {"joined": True}
    # Share a lock with editors. No member can opt in to changed or unpublished terms.
    item = await db.get(Bulletin, activity_id, with_for_update={"read": True})
    now = exchange.clock()
    if not item or item.kind != "activity" or not item.published or not item.start <= now < item.end:
        raise APIError("activity_closed", "This activity is unavailable", 409)
    _check_revision(item.revision, data.revision)
    if not await db.get(Participation, (item.id, uid)):
        db.add(Participation(user_id=uid, activity_id=item.id, revision=data.revision,
                             joined=now, request_id=data.request_id))
        await db.commit()
    return {"joined": True}
