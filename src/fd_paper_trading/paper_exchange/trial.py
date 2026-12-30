"""Admission for a single isolated, invitation-only, simulated trading venue."""
import asyncio
import hashlib
import logging
import secrets
from uuid import UUID

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from ..persistence.models import User
from . import access, trial_progress
from .deployment import verify_workspace
from .models import VenueConfig
from .trial_mail import MAX_SEATS, TrialSettings, address
from .trial_models import TrialChallenge as Challenge, retired

INVITE_TTL = 24 * 3600
RESET_TTL = 15 * 60


def _pending(at: int):
    return (Challenge.consumed_at.is_(None), Challenge.revoked_at.is_(None), Challenge.expires_at > at)


def _digest(code: str) -> str:
    return hashlib.sha256(code.strip().lower().encode()).hexdigest()


def invalid_code() -> APIError:
    return APIError("trial_invalid_code", "Invalid or expired verification code")


async def _lock_venue(db: AsyncSession) -> None:
    # Serialize only admission and capacity changes, never password hashing,
    # SMTP, ordinary trading, or the sign-in path.
    venue = await db.scalar(select(VenueConfig).where(VenueConfig.id == 1).with_for_update())
    if not venue or not venue.trial_mode or venue.source != "local_synthetic":
        raise APIError("trial_unavailable", "A dedicated trial database is required", 503)
    verify_workspace(venue.workspace_id)


async def _registered(db: AsyncSession) -> int:
    # Disabled customers retain their ledger and occupy a seat.
    return await db.scalar(select(func.count(User.id)).where(~retired(User.id)))


def summary(row, at: int) -> dict:
    status = "pending"
    if row.consumed_at is not None:
        status = "used"
    elif row.revoked_at is not None:
        status = "revoked"
    elif row.expires_at <= at:
        status = "expired"
    return {"id": row.id, "email": row.email, "created_at": row.created_at,
            "expires_at": row.expires_at, "status": status,
            "batch": row.batch if row.issued_by else None}


async def invitations(db: AsyncSession, settings: TrialSettings, batch: str | None = None) -> dict:
    # These counts are for display. Only issuance and redemption reserve
    # capacity under the venue lock. Reporting must never hold that lock.
    at = access.now()
    pending = and_(*_pending(at))
    rows = await trial_progress.directory(db, pending, batch, MAX_SEATS + 50)
    items = [dict(summary(row, at), verified_at=row.verified_at, login_at=row.login_at,
                  funded_at=row.funded_at, first_order_at=row.first_order_at) for row in rows]
    reserved = await db.scalar(select(func.count(Challenge.id)).where(Challenge.purpose == "invite", pending))
    return {"items": items, "limit": settings.limit, "registered": await _registered(db),
            "pending": reserved, "batches": await trial_progress.groups(db, at)}


async def _deliver(db: AsyncSession, settings: TrialSettings, row: Challenge, code: str) -> bool:
    await db.commit()
    try:
        await asyncio.to_thread(settings.send, row.email, code, row.purpose)
        return True
    except Exception:
        # SMTP failures can include the message and the recipient. Never echo
        # them. A concurrent reissue has a different id and must stay usable.
        logging.getLogger(__name__).warning("Trial %s delivery failed", row.purpose)
        await db.execute(update(Challenge).where(Challenge.id == row.id, *_pending(access.now()))
                         .values(revoked_at=access.now()))
        await db.commit()
        return False


async def _issue(db: AsyncSession, email: str, purpose: str, *, issued_by=None, user_id=None, batch="default"):
    # The caller holds the venue row (invite) or account row (reset).
    await db.execute(delete(Challenge).where(Challenge.purpose == purpose, Challenge.email == email))
    code = secrets.token_hex(16)
    at = access.now()
    row = Challenge(purpose=purpose, email=email, digest=_digest(code), issued_by=issued_by, batch=batch,
                    user_id=user_id, created_at=at, expires_at=at + (INVITE_TTL if purpose == "invite" else RESET_TTL))
    db.add(row)
    return row, code


async def invite(db: AsyncSession, settings: TrialSettings, recipient: str, *,
                 admin: User | None, batch: str | None = None) -> dict:
    email = address(recipient)
    await _lock_venue(db)
    count = await _registered(db)
    if admin is None:
        if count or await db.scalar(select(User.id).limit(1)):
            raise APIError("trial_invitation_closed", "Bootstrap is only available before first signup", 409)
        # Exactly one bootstrap invitation may be active, even on an address change.
        await db.execute(update(Challenge).where(Challenge.purpose == "invite", *_pending(access.now()))
                         .values(revoked_at=access.now()))
    elif await db.scalar(select(User.id).where(User.email == email)):
        raise APIError("trial_already_registered", "Account already registered", 409)
    reserved = await db.scalar(select(func.count(Challenge.id)).where(
        Challenge.purpose == "invite", Challenge.email != email, *_pending(access.now())))
    if count + reserved >= settings.limit:
        raise APIError("trial_capacity", "All seats are reserved", 409)
    # Reissuing the same customer's invitation cannot change its cohort.
    prior_batch = await db.scalar(select(Challenge.batch).where(
        Challenge.purpose == "invite", Challenge.email == email, Challenge.issued_by.is_not(None)))
    if prior_batch and batch and prior_batch != batch:
        raise APIError("trial_batch_conflict", "Recipient already belongs to another trial batch", 409)
    batch = prior_batch or batch or "default"
    row, code = await _issue(db, email, "invite", issued_by=admin.id if admin else None, batch=batch)
    db.add(access.AdminAudit(actor=admin.email if admin else "local-cli", target=email,
                             action="trial_invite", reason="Trial seat reserved", intent={"batch": batch}))
    if not await _deliver(db, settings, row, code):
        raise APIError("trial_unavailable", "Invitation delivery failed", 503)
    return summary(row, access.now())


async def revoke(db: AsyncSession, invitation: UUID, admin: User) -> None:
    await _lock_venue(db)
    at = access.now()
    email = await db.scalar(update(Challenge).where(Challenge.id == invitation, Challenge.purpose == "invite",
                                                    *_pending(at)).values(revoked_at=at).returning(Challenge.email))
    if not email:
        raise APIError("trial_invitation_closed", "Invitation is no longer pending", 409)
    db.add(access.AdminAudit(actor=admin.email, target=email, action="trial_revoke", reason="Trial seat released"))
    await db.commit()


async def check_invite(db: AsyncSession, recipient: str, code: str | None, password: str, referral: str | None) -> str:
    if not code or referral:
        raise APIError("trial_required", "A personal trial invitation is required", 403)
    if len(password) < 12:
        raise APIError("trial_password", "Use a password of at least 12 characters")
    email = address(recipient)
    match = await db.scalar(select(Challenge.id).where(Challenge.purpose == "invite", Challenge.email == email,
                                                       Challenge.digest == _digest(code), *_pending(access.now())))
    if not match:
        raise invalid_code()
    return email


async def claim(db: AsyncSession, settings: TrialSettings, email: str, code: str) -> Challenge:
    # Re-check after hashing and waiting. Consumption and user creation share
    # the same commit, including the default group and verification event.
    await _lock_venue(db)
    row = await db.scalar(select(Challenge).where(Challenge.purpose == "invite", Challenge.email == email,
                                                  Challenge.digest == _digest(code)).with_for_update())
    at = access.now()
    if not row or summary(row, at)["status"] != "pending":
        raise invalid_code()
    if await _registered(db) >= settings.limit:
        raise APIError("trial_capacity", "Trial account limit reached", 409)
    row.consumed_at = at
    return row


async def request_reset(factory, settings: TrialSettings, email: str) -> None:
    # Run after returning the same response for every address. Both reissue
    # and consumption lock the account before taking a challenge lock.
    async with factory() as db:
        uid = await db.scalar(select(User.id).where(User.email == email))
        user = await access.locked_user(db, uid) if uid else None
        if not user or not user.is_active:
            return
        row, code = await _issue(db, email, "reset", user_id=user.id)
        await _deliver(db, settings, row, code)


async def consume_reset(db: AsyncSession, email: str, code: str) -> User:
    uid = await db.scalar(select(User.id).where(User.email == email))
    user = await access.locked_user(db, uid) if uid else None
    if not user or not user.is_active:
        raise invalid_code()
    at = access.now()
    used = await db.scalar(update(Challenge).where(
        Challenge.purpose == "reset", Challenge.email == email, Challenge.user_id == uid,
        Challenge.digest == _digest(code), *_pending(at),
    ).values(consumed_at=at).returning(Challenge.id))
    if not used:
        raise invalid_code()
    return user
