"""Admission receipts and one-use challenges for an isolated trial."""
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import User
from .deployment import trial_enabled as trial_enabled


class TrialChallenge(ExchangeBase):
    __tablename__ = "exchange_trial_challenges"
    __table_args__ = (
        UniqueConstraint("purpose", "email", name="uq_exchange_trial_recipient"),
        UniqueConstraint("digest", name="uq_exchange_trial_digest"),
        CheckConstraint("purpose IN ('invite', 'reset', 'signup')", name="ck_exchange_trial_purpose"),
        CheckConstraint("purpose <> 'reset' OR user_id IS NOT NULL", name="ck_exchange_trial_reset"),
        CheckConstraint("expires_at > created_at", name="ck_exchange_trial_expiry"),
        CheckConstraint("length(digest) = 64", name="ck_exchange_trial_digest"),
        CheckConstraint("initial_usdt BETWEEN 1 AND 1000000", name="ck_trial_initial_usdt"),
        CheckConstraint("delivery IN ('email', 'manual', 'public') AND "
                        "(delivery <> 'manual' OR (purpose = 'invite' AND issued_by IS NOT NULL)) AND "
                        "(email IS NOT NULL OR (delivery = 'manual' AND consumed_at IS NULL AND user_id IS NULL))",
                        name="ck_trial_delivery"),
        CheckConstraint("(purpose = 'signup') = (delivery = 'public') AND "
                        "(purpose <> 'signup' OR (user_id IS NOT NULL AND consumed_at IS NOT NULL AND "
                        "issued_by IS NULL AND revoked_at IS NULL AND initial_usdt = 10000))",
                        name="ck_trial_public"),
        Index("ix_exchange_trial_issued", "purpose", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # A NULL recipient is an unclaimed manual seat. The existing unique
    # (purpose, email) index still serializes all bound addresses.
    email: Mapped[str | None] = mapped_column(String(254))
    delivery: Mapped[str] = mapped_column(String(8), default="email", server_default="email")
    initial_usdt: Mapped[int] = mapped_column(Integer, default=10000, server_default="10000")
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

    @classmethod
    def admission(cls):
        """A completed registration, independent of today's signup policy."""
        return cls.purpose.in_(("invite", "signup")) & cls.consumed_at.is_not(None)


def retired(uid):
    """An account's admission record holds its permanent retirement marker."""
    return select(TrialChallenge.id).where(
        TrialChallenge.user_id == uid, TrialChallenge.admission(), TrialChallenge.retired_at.is_not(None),
    ).exists()
