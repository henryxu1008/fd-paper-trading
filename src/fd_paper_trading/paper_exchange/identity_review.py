"""Manual review decisions and restricted evidence for pending cases."""

from typing import Literal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, LargeBinary, String, select, update
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, identity_materials, permissions
from .access import AdminAudit

Decision = Literal["approved", "rejected", "needs_documents"]
Status = Literal["pending", "approved", "rejected", "needs_documents"]
Reason = Literal["materials_checked", "identity_mismatch", "eligibility_not_met",
                 "document_missing", "document_unreadable", "document_expired"]
REASONS = {
    "approved": {"materials_checked"},
    "rejected": {"identity_mismatch", "eligibility_not_met"},
    "needs_documents": {"document_missing", "document_unreadable", "document_expired"},
}
AUDIT_ACTION = "identity_review"
PAGE_SIZE = 25


class IdentityReview(ExchangeBase):
    __tablename__ = "exchange_identity_reviews"
    __table_args__ = (
        CheckConstraint("status IN ('pending','approved','rejected','needs_documents') AND revision > 0",
                        name="ck_identity_review_status"),
        CheckConstraint("(status = 'pending') = (review_id IS NULL)", name="ck_identity_review_decision"),
        CheckConstraint("(sealed_material IS NULL) = (material_expires_at IS NULL) "
                        "AND (sealed_material IS NULL OR status = 'pending')", name="ck_identity_material_pair"),
        Index("ix_identity_review_queue", "status", "submitted_at", "user_id"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    status: Mapped[str] = mapped_column(String(20))
    revision: Mapped[int] = mapped_column(BigInteger)
    submitted_at: Mapped[int] = mapped_column(BigInteger)
    review_id: Mapped[int | None] = mapped_column(ForeignKey(AdminAudit.id), nullable=True)
    sealed_material: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    material_expires_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


def view(case: IdentityReview | None, audit: AdminAudit | None = None) -> dict:
    if case is None:
        return {"status": "not_requested", "revision": 0}
    return {
        "status": case.status, "revision": case.revision, "submitted_at": case.submitted_at,
        "reviewed_at": audit.time if audit else None, "reason": audit.reason if audit else None,
        "materials_available": material_available(case),
    }


def material_available(case: IdentityReview) -> bool:
    return case.material_expires_at is not None and case.material_expires_at > access.now()


async def read(db, user_id: UUID) -> dict:
    case = await db.get(IdentityReview, user_id)
    audit = await db.get(AdminAudit, case.review_id) if case and case.review_id is not None else None
    return view(case, audit)


async def submit(db, user: User, revision: int, sealed: bytes) -> dict:
    # The interactive-session dependency holds the user's row lock through commit.
    if user.is_admin:
        raise APIError("protected_admin", "Administrator accounts are protected", 403)
    case = await db.get(IdentityReview, user.id, with_for_update=True)
    if case and case.status == "pending" and material_available(case):
        return view(case)
    if (case is None and revision != 0) or (
        case is not None and (case.status not in ("pending", "needs_documents") or case.revision != revision)
    ):
        raise APIError("revision_changed", "The review has changed", 409)
    if case is None:
        case = IdentityReview(user_id=user.id, status="pending", revision=1, submitted_at=access.now())
        db.add(case)
    else:
        case.status, case.submitted_at, case.review_id = "pending", access.now(), None
        case.revision += 1
    case.sealed_material = sealed
    case.material_expires_at = case.submitted_at + identity_materials.RETENTION_SECONDS
    result = view(case)
    await db.commit()
    return result


async def open_materials(db, admin: User, user_id: UUID, revision: int, key: str) -> dict:
    target = await permissions.managed_account(db, user_id)
    row = (await db.execute(select(IdentityReview.status, IdentityReview.revision,
                                  IdentityReview.material_expires_at, IdentityReview.sealed_material)
                            .where(IdentityReview.user_id == user_id))).one_or_none()
    if not target.is_active or row is None or row.status != "pending" or row.revision != revision:
        raise APIError("revision_changed", "The review has changed", 409)
    if not row.sealed_material or row.material_expires_at <= access.now():
        raise APIError("identity_materials_expired", "There are no current identity materials", 404)
    materials = identity_materials.unseal(key, user_id, row.sealed_material)
    db.add(AdminAudit(actor=admin.email, target=target.email, action="identity_material_view",
                      reason="review_materials", intent={"fields": {"revision": revision}}))
    await db.commit()
    return materials


async def purge_materials(db, cutoff: int) -> int:
    rows = select(IdentityReview.user_id).where(IdentityReview.material_expires_at <= cutoff).order_by(
        IdentityReview.material_expires_at, IdentityReview.user_id,
    ).limit(100).with_for_update(skip_locked=True)
    removed = await db.scalars(update(IdentityReview).where(IdentityReview.user_id.in_(rows))
                              .values(sealed_material=None, material_expires_at=None)
                              .returning(IdentityReview.user_id))
    return len(removed.all())


async def queue(db, status: Status | None, offset: int, term: str) -> dict:
    statement = (select(IdentityReview, User.email, AdminAudit)
                 .join(User, User.id == IdentityReview.user_id)
                 .outerjoin(AdminAudit, AdminAudit.id == IdentityReview.review_id)
                 .where(User.is_active, ~User.is_admin))
    if status:
        statement = statement.where(IdentityReview.status == status)
    if term:
        statement = statement.where(User.email.icontains(term, autoescape=True))
    rows = (await db.execute(statement.order_by(IdentityReview.submitted_at.desc(), IdentityReview.user_id)
                             .offset(offset).limit(PAGE_SIZE + 1))).all()
    return {
        "items": [{**view(case, audit), "user_id": str(case.user_id), "email": email,
                   "reviewer": audit.actor if audit else None} for case, email, audit in rows[:PAGE_SIZE]],
        "next": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
    }


async def decide(db, admin: User, user_id: UUID, *, decision: Decision, reason: Reason,
                 revision: int, request_id: UUID) -> dict:
    if reason not in REASONS[decision]:
        raise APIError("invalid_identity_reason", "Choose a reason for this decision", 422)
    target = await permissions.managed_account(db, user_id)
    intent = {"fields": {"decision": decision, "revision": revision}}
    previous = await db.scalar(select(AdminAudit).where(
        AdminAudit.actor == admin.email, AdminAudit.request_id == request_id,
    ))
    if previous:
        if (previous.action, previous.target, previous.reason, previous.intent) != (
            AUDIT_ACTION, target.email, reason, intent,
        ):
            raise APIError("conflict", "Request already used for a different operation", 409)
        return {"id": previous.id, "replayed": True}
    case = await db.get(IdentityReview, user_id, with_for_update=True)
    if not target.is_active or case is None or case.revision != revision or case.status != "pending":
        raise APIError("revision_changed", "The review has changed", 409)
    if decision == "approved":
        if not material_available(case):
            raise APIError("identity_materials_expired", "Current identity materials are required for approval", 409)
        inspected = await db.scalar(select(AdminAudit.id).where(
            AdminAudit.actor == admin.email, AdminAudit.target == target.email,
            AdminAudit.action == "identity_material_view", AdminAudit.intent == {"fields": {"revision": revision}},
        ).limit(1))
        if not inspected:
            raise APIError("identity_materials_unread", "Open the current identity materials before approval", 409)
    audit = AdminAudit(actor=admin.email, target=target.email, request_id=request_id,
                       action=AUDIT_ACTION, reason=reason, intent=intent)
    db.add(audit)
    await db.flush()
    case.status, case.review_id = decision, audit.id
    case.sealed_material, case.material_expires_at = None, None
    case.revision += 1
    result = {"id": audit.id, "replayed": False}
    await db.commit()
    return result
