"""Coordinate account-wide revocation without coupling session reads to execution."""
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from ..persistence.models import ApiToken, User
from .access import AdminAudit, Login, Recovery, now
from .ops_identity import VENUE_IDENTITY
from .trial_models import TrialChallenge


async def revoke_all(db: AsyncSession, uid: UUID, *, clear_recovery=False, keep_session: UUID | None = None) -> None:
    from .developer import revoke_all as revoke_developer_keys
    from .venue_control import revoke_authorizations
    from .webhooks import revoke_all as revoke_webhooks

    logins = delete(Login).where(Login.user_id == uid)
    if keep_session is not None:
        logins = logins.where(Login.id != keep_session)
    await db.execute(logins)
    await db.execute(update(ApiToken).where(ApiToken.user_id == uid, ApiToken.revoked_at.is_(None))
                     .values(revoked_at=datetime.now(UTC)))
    await revoke_developer_keys(db, uid)
    await revoke_authorizations(db, uid)
    await revoke_webhooks(db, uid)
    # The offline operator may not have the API's environment. Use the
    # durable binding, including on a regular venue after a schema rollback.
    venue = await db.scalar(text(VENUE_IDENTITY))
    if venue and venue.get("trial_mode"):
        await db.execute(update(TrialChallenge).where(
            (TrialChallenge.user_id == uid) | (TrialChallenge.issued_by == uid),
            TrialChallenge.consumed_at.is_(None), TrialChallenge.revoked_at.is_(None),
        ).values(revoked_at=now()))
    if clear_recovery:
        await db.execute(delete(Recovery).where(Recovery.user_id == uid))


async def set_admin(db: AsyncSession, email: str, grant: bool) -> None:
    """Out-of-band only. The local operator must identify an existing account."""
    from .permissions import Assignment

    user = await db.scalar(select(User).where(User.email == email).options(lazyload("*")).with_for_update())
    if not user or (grant and not user.is_active):
        raise ValueError("An existing, active practice account is required")
    if user.is_admin == grant:
        raise ValueError("Account already has the requested role")
    user.is_admin = grant
    # A later demotion must not reactivate a forgotten delegated role.
    await db.execute(delete(Assignment).where(Assignment.user_id == user.id))
    await revoke_all(db, user.id, clear_recovery=True)
    db.add(AdminAudit(actor="local-cli", target=user.email, action="grant_admin" if grant else "revoke_admin",
                      reason="Local operator"))
    await db.commit()
