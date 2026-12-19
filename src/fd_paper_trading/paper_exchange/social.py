"""Local community visibility, public read models and consent-scoped writes."""

import hashlib
import json
import unicodedata
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ..api.errors import APIError
from ..persistence.models import User
from . import access, strategies
from .access import AdminAudit
from .social_models import Bookmark, Item, Profile, Receipt, Report

PAGE = 20


def _missing():
    raise APIError("not_found", "This community item is no longer available", 404)


def _text(value: str, minimum=1):
    value = value.strip()
    if len(value) < minimum or any(
        unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in value
    ):
        raise APIError("invalid_content", "Enter a valid plain-text message")
    return value


async def _alias(db: AsyncSession, uid: UUID) -> str:
    query = select(Profile.alias).where(Profile.user_id == uid)
    if name := await db.scalar(query):
        return name
    # A viewer sees their own pseudonym before consenting to publish. Empty
    # profiles never appear in the feed, directory or other people's requests.
    # Take the FK lock before competing for the new profile's unique key.
    # A simultaneous first post already holds the user lock in this order.
    active = await db.scalar(select(User.id).where(User.id == uid, User.is_active)
                             .with_for_update(read=True, key_share=True))
    if not active:
        _missing()
    await db.execute(insert(Profile).values(user_id=uid).on_conflict_do_nothing(index_elements=[Profile.user_id]))
    return (await db.execute(query)).scalar_one()


def _active(model):
    return ~model.hidden & ~model.withdrawn


def _roots():
    # A share expires with its *specific* public id. Alias reuse can never
    # reopen a thread. The original signal's visibility rules stay authoritative.
    listings = strategies.published().subquery()
    live = select(listings.c.id).where(
        listings.c.id == Item.publication_id, listings.c.user_id == Item.user_id,
    ).exists()
    return select(Item.id).join(User, User.id == Item.user_id).where(
        Item.post_id.is_(None), _active(Item), User.is_active, or_(Item.publication_id.is_(None), live),
    ).correlate(None)


def _visible():
    # Also apply the parent gate for comments reached directly by id.
    return _active(Item) & func.coalesce(Item.post_id, Item.id).in_(_roots())


def _reported(uid):
    return select(Report.id).where(Report.item_id == Item.id, Report.user_id == uid).exists()


async def _page(db, query, key, before):
    if before is not None:
        query = query.where(key < before)
    rows = (await db.execute(query.order_by(key.desc()).limit(PAGE + 1))).all()
    return rows[:PAGE], rows[PAGE - 1][0].id if len(rows) > PAGE else None


def _entry(row, uid):
    item = row[0]
    return dict(id=item.id, author=row.alias, mine=item.user_id == uid,
                text=item.text, created_at=item.created_at, reported=row.reported)


async def _traders(exchange, ids, days):
    # Batch all attachments on the page. Reuse the signal directory's field
    # allowlist and opt-in performance query, never a saved strategy snapshot.
    if not ids:
        return {}
    listings = await strategies.traders(exchange.session, exchange.user_id, exchange.clock(), days, listings=ids)
    return {row["id"]: row for row in listings["items"] if row["social_author"]}


async def feed(exchange, view, author, before, days):
    db, uid = exchange.session, exchange.user_id
    me = await _alias(db, uid)
    await db.commit()
    reply = aliased(Item)
    total = select(func.count()).select_from(reply).join(User, User.id == reply.user_id).where(
        reply.post_id == Item.id, _active(reply), User.is_active,
    ).correlate(Item).scalar_subquery()
    saved = select(Bookmark.item_id).where(Bookmark.user_id == uid, Bookmark.item_id == Item.id).exists()
    query = select(
        Item, Profile.alias, _reported(uid).label("reported"), saved.label("saved"), total.label("comments"),
    ).join(Profile, Profile.user_id == Item.user_id).where(Item.id.in_(_roots()))
    if view == "mine":
        query = query.where(Item.user_id == uid)
    if view == "saved":
        query = query.where(saved)
    if author:
        query = query.where(Profile.alias == author)
    rows, cursor = await _page(db, query, Item.id, before)
    listings = await _traders(exchange, {r[0].publication_id for r in rows if r[0].publication_id}, days)
    items = []
    for row in rows:
        identity = row[0].publication_id
        trader = listings.get(identity)
        # A concurrent withdrawal between these two reads must not downgrade
        # a strategy discussion to public text.
        if identity and (not trader or trader["social_author"] != row.alias):
            continue
        items.append(dict(_entry(row, uid), trader=trader, saved=row.saved, comments=row.comments))
    return dict(me=me, items=items, before=cursor)


async def profile(exchange, author, days):
    db, uid = exchange.session, exchange.user_id
    owner = await db.scalar(select(Profile.user_id).join(User, User.id == Profile.user_id).where(
        Profile.alias == author, User.is_active,
    ))
    if not owner:
        _missing()
    posts, comments, ids = (await db.execute(select(
        func.count().filter(Item.post_id.is_(None)), func.count().filter(Item.post_id.is_not(None)),
        func.array_agg(Item.publication_id.distinct()).filter(Item.publication_id.is_not(None)),
    ).where(Item.user_id == owner, _visible()))).one()
    if not (owner == uid or posts or comments):
        _missing()
    listings = await _traders(exchange, set(ids or ()), days)
    return dict(author=author, mine=owner == uid, posts=posts, comments=comments,
                traders=list(listings.values()))


async def _root(db, ident, *, writing=True):
    # Lock only the thread, never the author's wallet or account. A concurrent
    # moderator/withdrawal waits for this write, or the write sees a hidden post.
    query = select(Item.id).where(
        Item.id == ident, Item.id.in_(_roots()), _active(Item),
    )
    if writing:
        query = query.with_for_update(read=True)
    if not await db.scalar(query):
        _missing()


async def comments(exchange, ident, before):
    db, uid = exchange.session, exchange.user_id
    await _root(db, ident, writing=False)
    query = select(Item, Profile.alias, _reported(uid).label("reported")).join(
        Profile, Profile.user_id == Item.user_id,
    ).join(User, User.id == Item.user_id).where(Item.post_id == ident, _visible(), User.is_active)
    rows, cursor = await _page(db, query, Item.id, before)
    return dict(items=[_entry(row, uid) for row in rows], before=cursor)


async def reports(db, view, before):
    query = select(Report, Item, Profile.alias).join(Item, Item.id == Report.item_id).join(
        Profile, Profile.user_id == Item.user_id,
    ).where(Report.status == "open" if view == "open" else Report.status != "open")
    rows, cursor = await _page(db, query, Report.id, before)
    return {"before": cursor, "items": [
        dict(id=r.id, item_id=item.id, kind="comment" if item.post_id else "post", author=alias,
             text=item.text, reason=r.reason, created_at=r.created_at, status=r.status,
             decision=r.decision, decided_at=r.decided_at) for r, item, alias in rows
    ]}


async def _publish(db, uid, post, data):
    if not data["consent"]:
        raise APIError("consent_required", "Confirm publication to other signed-in members")
    message = _text(data["text"])
    listing = data.get("publication_id")
    if listing:
        source = await strategies.source(db, listing)
        if not source or source.user_id != uid:
            raise APIError("trader_unavailable", "Share one of your published strategies", 409)
    if post is not None:
        await _root(db, post)
    await _alias(db, uid)
    item = Item(user_id=uid, post_id=post, publication_id=listing, text=message, created_at=access.now())
    db.add(item)
    await db.flush()
    return item.id


async def _flag(db, uid, target, reason):
    item = await db.scalar(select(Item).where(Item.id == target, _visible()).with_for_update(read=True))
    if not item:
        _missing()
    if item.user_id == uid:
        raise APIError("own_report", "Withdraw your own post or comment instead")
    report = await db.scalar(insert(Report).values(
        item_id=target, user_id=uid, reason=_text(reason, 3), created_at=access.now(),
    ).on_conflict_do_nothing().returning(Report.id))
    if report is None:
        raise APIError("already_reported", "This item has already been reported by you", 409)
    return report


async def _resolve(db, actor, request_id, report_id, data):
    # Serialize decisions on the item BEFORE inspecting the report status.
    # Hiding it closes all remaining reports in the same audit transaction.
    item = await db.scalar(select(Item).join(Report, Report.item_id == Item.id).where(
        Report.id == report_id,
    ).with_for_update(of=Item))
    if not item:
        _missing()
    report = await db.get(Report, report_id)
    if report.status != "open":
        raise APIError("report_closed", "Another moderator has reviewed this report", 409)
    if await db.scalar(select(AdminAudit.id).where(
        AdminAudit.actor == actor.email, AdminAudit.request_id == request_id,
    )):
        raise APIError("idempotency_conflict", "This operation id is already in use", 409)
    action, reason = data["action"], _text(data["reason"], 3)
    now = access.now()
    if action == "hide":
        item.hidden = True
        await db.execute(update(Report).where(
            Report.item_id == item.id, Report.status == "open",
        ).values(status="hidden", decision=reason, decided_at=now))
    else:
        report.status, report.decision, report.decided_at = "dismissed", reason, now
    db.add(AdminAudit(actor=actor.email, target=f"social/{item.id}/report/{report_id}",
                      request_id=request_id, action="social_" + action, reason=reason))
    return report_id


async def execute(db: AsyncSession, actor: User, request_id: UUID, op: str, target: int | None, data: dict):
    """The caller verifies an interactive session and holds the actor's row lock."""
    uid = actor.id
    intent = hashlib.sha256(json.dumps([op, target, data], sort_keys=True).encode()).hexdigest()
    previous = await db.get(Receipt, (uid, request_id))
    if previous:
        if previous.intent != intent:
            raise APIError("idempotency_conflict", "This request belongs to another operation", 409)
        return dict(id=previous.result, replayed=True)

    result = target
    if op in ("post", "comment"):
        result = await _publish(db, uid, target, data)
    elif op == "save":
        if data["saved"]:
            await _root(db, target)
            await db.execute(insert(Bookmark).values(user_id=uid, item_id=target).on_conflict_do_nothing())
        else:
            await db.execute(delete(Bookmark).where(Bookmark.user_id == uid, Bookmark.item_id == target))
    elif op == "withdraw":
        item = await db.scalar(select(Item).where(Item.id == target, Item.user_id == uid).with_for_update())
        if not item:
            _missing()
        item.withdrawn = True
    elif op == "report":
        result = await _flag(db, uid, target, data["reason"])
    elif op == "resolve":
        result = await _resolve(db, actor, request_id, target, data)
    else:
        raise ValueError("Unknown community operation")
    db.add(Receipt(user_id=uid, request_id=request_id, intent=intent, result=result))
    await db.commit()
    return dict(id=result, replayed=False)
