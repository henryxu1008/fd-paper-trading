"""Irreversible trial retirement and bounded retention on the elected writer."""
import secrets
from uuid import uuid4

from sqlalchemy import delete, func, select, update

from ..errors import APIError
from ..persistence.models import ApiToken
from . import access, account_lifecycle, permissions, privacy_support, rules, strategies
from .access import AdminAudit, SecurityEvent
from .activity_models import Participation
from .authenticator import Authenticator
from .community import Contestant, Membership
from .developer import DeveloperKey
from .discipline import Discipline
from .journal import Journal
from .identity_review import IdentityReview, purge_materials
from .models import (
    CopyPlan, Following, Message, MobileQuickPreference, NotificationPreference, PriceAlert,
    ResearchReport, Trade, Wallet,
)
from .quant_models import PortfolioPolicy
from .real_funding import Account as RealAccount, Request as RealRequest
from .social_models import Appeal, Bookmark, Item, Profile, Receipt, Report
from .trial_models import TrialChallenge as Challenge

RETENTION_DAYS = 30
REMOVED = "[removed]"


def admission(uid):
    return select(Challenge).where(
        Challenge.admission(), Challenge.user_id == uid, Challenge.retired_at.is_(None),
    )


async def blockers(db, user):
    result = []
    if await permissions.current(db, user) != "member":
        result.append("staff_role")
    if not await db.scalar(select(admission(user.id).exists())):
        result.append("not_invited")
    orders, plans = (await db.execute(select(
        select(Trade.id).where(Trade.user_id == user.id, Trade.status.in_(rules.ACTIVE)).exists(),
        select(CopyPlan.id).where(CopyPlan.user_id == user.id, CopyPlan.status != "STOPPED").exists(),
    ))).one()
    if orders:
        result.append("active_orders")
    if plans:
        result.append("active_plans")
    real_balance, pending_deposit = (await db.execute(select(
        select(RealAccount.user_id).where(
            RealAccount.user_id == user.id, RealAccount.available + RealAccount.held > 0,
        ).exists(),
        select(RealRequest.id).where(
            RealRequest.user_id == user.id, RealRequest.kind == "deposit", RealRequest.state == "pending",
        ).exists(),
    ))).one()
    if real_balance or pending_deposit:
        result.append("real_funds")
    return result


def tombstone():
    return f"closed-{uuid4().hex}@removed.invalid"


async def retire(db, user):
    # Owner already holds the fresh interactive user lock. Wait for in-flight
    # trades and re-evaluate inside the wallet lock. Never grant a new wallet.
    uid, email, replacement = user.id, user.email, tombstone()
    await db.scalar(select(Wallet.user_id).where(Wallet.user_id == uid).with_for_update())
    if await blockers(db, user):
        raise APIError("privacy_blocked", "Resolve open orders, plans or staff roles first", 409)
    receipt = (await db.scalars(admission(uid).with_for_update())).one_or_none()
    if not receipt:
        raise APIError("privacy_blocked", "A registered trial account is required", 409)

    await account_lifecycle.revoke_all(db, uid, clear_recovery=True)
    await strategies.withdraw_all(db, uid)
    await db.execute(delete(Challenge).where(Challenge.purpose == "reset", Challenge.user_id == uid))
    for model in (Authenticator, ApiToken, DeveloperKey, Membership, Contestant, Journal, Following,
                  ResearchReport, MobileQuickPreference, NotificationPreference, PriceAlert, Message,
                  Discipline, Bookmark, Receipt, Participation, IdentityReview):
        await db.execute(delete(model).where(model.user_id == uid))
    await db.execute(delete(PortfolioPolicy).where(PortfolioPolicy.owner == uid))
    await db.execute(update(Profile).where(Profile.user_id == uid).values(alias="Closed-" + secrets.token_hex(5)))
    await db.execute(update(Item).where(Item.user_id == uid).values(text=REMOVED))
    await db.execute(update(Report).where(Report.user_id == uid).values(reason=REMOVED))
    await db.execute(update(Appeal).where(
        Appeal.item_id.in_(select(Item.id).where(Item.user_id == uid)), Appeal.reason.is_not(None),
    ).values(reason=REMOVED))
    await db.execute(update(AdminAudit).where(AdminAudit.target == email).values(
        target=replacement, reason=REMOVED, intent=None))
    await db.execute(update(AdminAudit).where(AdminAudit.actor == email).values(
        actor=replacement, reason=REMOVED, intent=None))
    await db.execute(update(SecurityEvent).where(SecurityEvent.user_id == uid).values(device=REMOVED))
    await privacy_support.erase(db, owner=uid)
    user.email, user.password_hash, user.is_active = replacement, "!", False
    receipt.email, receipt.digest, receipt.retired_at = replacement, secrets.token_hex(32), access.now()
    db.add(SecurityEvent(user_id=uid, action="account_closed", device=REMOVED))


async def purge(db):
    """Use wall time, not replay time. A locked row is retried next cycle."""
    cutoff = access.now() - RETENTION_DAYS * 86400
    terminal = func.least(Challenge.consumed_at, Challenge.revoked_at, Challenge.expires_at)
    rows = list(await db.scalars(select(Challenge).where(
        Challenge.retired_at.is_(None), terminal <= cutoff,
        (Challenge.purpose == "reset") | Challenge.consumed_at.is_(None),
    ).order_by(terminal, Challenge.id).limit(100).with_for_update(skip_locked=True)))
    for row in rows:
        if row.purpose == "reset":
            await db.delete(row)
            continue
        replacement = tombstone()
        await db.execute(update(AdminAudit).where(
            AdminAudit.target == row.email, AdminAudit.action.in_(("trial_invite", "trial_revoke")),
        ).values(target=replacement))
        row.retired_at, row.email, row.digest = access.now(), replacement, secrets.token_hex(32)
    return len(rows) + await privacy_support.erase(db, cutoff=cutoff) + await purge_materials(db, access.now())
