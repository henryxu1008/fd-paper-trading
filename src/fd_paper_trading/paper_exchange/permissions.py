"""Fixed PyCasbin policy, with one transactional assignment per practice account."""

from typing import Literal
from uuid import UUID

import casbin
from sqlalchemy import CheckConstraint, ForeignKey, String, select
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from .access import locked_user

Role = Literal["member", "operator", "analyst", "auditor", "moderator", "support"]
PERMISSIONS = ("users", "roles", "runtime", "audit", "audit_export", "moderation", "support",
               "operations", "analytics", "analytics_export", "incident_manage", "metrics_export")


class Assignment(ExchangeBase):
    __tablename__ = "exchange_assignments"
    # Neither member (absence of assignment) nor administrator (CLI only)
    # is assignable in this table.
    __table_args__ = (CheckConstraint("role IN ('operator','analyst','auditor','moderator','support')"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))


def _policy():
    model = casbin.Model()
    model.load_model_from_text("""
[request_definition]
r = role, permission
[policy_definition]
p = role, permission
[policy_effect]
e = some(where (p.eft == allow))
[matchers]
m = r.role == p.role && r.permission == p.permission
""")
    enforcer = casbin.Enforcer(model)
    for role, allowed in {
        "admin": PERMISSIONS,
        "operator": ("operations", "analytics"),
        "analyst": ("analytics", "analytics_export"),
        "auditor": ("runtime", "audit", "audit_export", "metrics_export"),
        "moderator": ("moderation",),
        "support": ("support",),
    }.items():
        for permission in allowed:
            enforcer.add_policy(role, permission)
    return enforcer


# Never cache identities or grants across databases. Only the fixed policy is shared.
_policy_engine = _policy()


def capabilities(role):
    # Enumerating the UI grants is not an authorization attempt. The role
    # has exactly its direct policies, so no denials need to be logged.
    return [permission for _, permission in _policy_engine.get_filtered_policy(0, role)]


async def current(db, user):
    if user.is_admin:
        return "admin"
    return await db.scalar(select(Assignment.role).where(Assignment.user_id == user.id)) or "member"


async def require(db, user, permission):
    """Caller must hold the interactive principal's row lock until the operation ends."""
    if not _policy_engine.enforce(await current(db, user), permission):
        raise APIError("forbidden", "This operation requires an additional permission", 403)
    return user


async def managed_account(db, target_id):
    # Reject other administrators before taking a second account lock. Check
    # again under that lock in case a concurrent CLI grant completed meanwhile.
    if await db.scalar(select(User.is_admin).where(User.id == target_id)):
        raise APIError("protected_admin", "Administrator accounts are protected", 403)
    from .trial_models import retired

    target = await locked_user(db, target_id)
    if not target or (not target.is_active and await db.scalar(select(retired(target_id)))):
        raise APIError("not_found", "Unknown account", 404)
    if target.is_admin:
        raise APIError("protected_admin", "Administrator accounts are protected", 403)
    return target
