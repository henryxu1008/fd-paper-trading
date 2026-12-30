"""Single-use challenges. Only the digest of a delivered secret is kept."""
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import User
from .deployment import trial_enabled as trial_enabled


class TrialChallenge(ExchangeBase):
    __tablename__ = "exchange_trial_challenges"
    __table_args__ = (
        UniqueConstraint("purpose", "email", name="uq_exchange_trial_recipient"),
        UniqueConstraint("digest", name="uq_exchange_trial_digest"),
        CheckConstraint("purpose IN ('invite', 'reset')", name="ck_exchange_trial_purpose"),
        CheckConstraint("purpose <> 'reset' OR user_id IS NOT NULL", name="ck_exchange_trial_reset"),
        CheckConstraint("expires_at > created_at", name="ck_exchange_trial_expiry"),
        CheckConstraint("length(digest) = 64", name="ck_exchange_trial_digest"),
        Index("ix_exchange_trial_issued", "purpose", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(254))
    purpose: Mapped[str] = mapped_column(String(8))
    batch: Mapped[str] = mapped_column(String(40), server_default="default")
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    consumed_at: Mapped[int | None] = mapped_column(BigInteger)
    retired_at: Mapped[int | None] = mapped_column(BigInteger)
    revoked_at: Mapped[int | None] = mapped_column(BigInteger)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    issued_by: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))


def retired(uid):
    """Only a consumed invitation can permanently retire a registered account."""
    return select(TrialChallenge.id).where(
        TrialChallenge.user_id == uid, TrialChallenge.purpose == "invite",
        TrialChallenge.consumed_at.is_not(None), TrialChallenge.retired_at.is_not(None),
    ).exists()
