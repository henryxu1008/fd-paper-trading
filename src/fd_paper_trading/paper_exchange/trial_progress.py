"""Read-only onboarding projections over existing verification, login and ledger facts."""
from uuid import UUID

from sqlalchemy import BigInteger, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from .access import SecurityEvent
from .models import Entry
from .trial_models import TrialChallenge as Invite


def _first_receipt(*where):
    # occurred_at is the market tick and can predate signup. Use the immutable
    # booking clock and ledger sequence, even when the trade has since closed.
    booked = func.coalesce(Entry.detail["booked_at"].as_string().cast(BigInteger), Entry.occurred_at)
    return (select(booked).where(Entry.user_id == Invite.user_id, *where)
            .order_by(Entry.sequence).limit(1).correlate(Invite).scalar_subquery())


def _milestones():
    # The original GRANT remains at sequence 1 even after a reset. Order
    # acceptance includes resting orders; cancellation does not erase it.
    return (
        Invite.consumed_at.label("verified_at"),
        select(func.min(SecurityEvent.time)).where(
            SecurityEvent.user_id == Invite.user_id, SecurityEvent.action == "login",
        ).correlate(Invite).scalar_subquery().label("login_at"),
        _first_receipt(Entry.sequence == 1, Entry.kind == "GRANT").label("funded_at"),
        _first_receipt(Entry.trade_id.is_not(None)).label("first_order_at"),
    )


async def progress(db: AsyncSession, uid: UUID) -> dict:
    query = select(*_milestones(), Invite.initial_usdt.label("grant"),
                   (Invite.delivery == "email").label("email_verified")).where(
        Invite.purpose == "invite", Invite.user_id == uid, Invite.consumed_at.is_not(None))
    row = (await db.execute(query)).mappings().one_or_none()
    if not row:
        raise APIError("trial_unavailable", "No verified trial account", 404)
    return dict(row, grant=str(row["grant"]), currency="USDT")


async def groups(db: AsyncSession, at: int) -> list[dict]:
    # The operator bootstrap consumes capacity but is not a customer.
    # An unbound code contributes one seat. Legacy "verified" means the
    # registration completed, independently of proof of email ownership.
    facts = select(Invite.batch, Invite.expires_at, Invite.revoked_at, *_milestones()).where(
        Invite.purpose == "invite", Invite.issued_by.is_not(None),
    ).subquery().c
    verified = facts.verified_at.is_not(None)
    logged_in = and_(verified, facts.login_at.is_not(None))
    funded = and_(logged_in, facts.funded_at.is_not(None))
    pending = and_(~verified, facts.revoked_at.is_(None), facts.expires_at > at)
    query = select(
        facts.batch, func.count().label("invited"),
        func.count().filter(pending).label("pending"),
        func.count().filter(verified).label("verified"),
        func.count().filter(logged_in).label("logged_in"),
        func.count().filter(funded).label("funded"),
        func.count().filter(funded, facts.first_order_at.is_not(None)).label("first_order"),
    ).group_by(facts.batch).order_by(facts.batch)
    return [dict(row) for row in (await db.execute(query)).mappings()]


async def directory(db: AsyncSession, pending, batch: str | None, limit: int):
    # Fetch actionable rows before history. Funnel totals above are never
    # computed from this bounded page. Omit code digests from the result set.
    query = select(Invite.id, Invite.email, Invite.created_at, Invite.expires_at, Invite.delivery, Invite.initial_usdt,
                   Invite.revoked_at, Invite.batch, Invite.issued_by, Invite.consumed_at, *_milestones()).where(
        Invite.purpose == "invite", Invite.retired_at.is_(None))
    if batch:
        query = query.where(Invite.issued_by.is_not(None), Invite.batch == batch)
    query = query.order_by(pending.desc(), Invite.created_at.desc(), Invite.id).limit(limit)
    return (await db.execute(query)).all()
