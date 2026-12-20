"""Owner-scoped releases and observations. No execution methods or credentials."""
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User


class PortfolioPolicy(ExchangeBase):
    __tablename__ = "exchange_portfolio_policies"

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    revision: Mapped[UUID]
    members: Mapped[list] = mapped_column(JSONB)
    limits: Mapped[dict] = mapped_column(JSONB)
    peak: Mapped[str] = mapped_column(String(112))
    failures: Mapped[dict] = mapped_column(JSONB)
    tripped: Mapped[str | None] = mapped_column(String(24))
    since: Mapped[int] = mapped_column(BigInteger)


class Version(ExchangeBase):
    __tablename__ = "exchange_strategy_versions"
    __table_args__ = (UniqueConstraint("plan_id", "digest", name="uq_exchange_strategy_definition"),)

    plan_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_copy_plans.id"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    definition: Mapped[dict] = mapped_column(JSONB)
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger)


class Decision(ExchangeBase):
    """Exactly one observation per closed bar and activation, even on a worker retry."""
    __tablename__ = "exchange_strategy_decisions"
    __table_args__ = (Index("ix_exchange_strategy_recent", "plan_id", "bar_end"),)

    plan_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_copy_plans.id"), primary_key=True)
    release: Mapped[UUID] = mapped_column(primary_key=True)
    bar_end: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[int]
    shadow: Mapped[bool]
    sequence: Mapped[int | None] = mapped_column(BigInteger)
    inputs: Mapped[dict] = mapped_column(JSONB)
    digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSONB)


class VersionAction(ExchangeBase):
    __tablename__ = "exchange_strategy_actions"
    __table_args__ = (Index("ix_exchange_strategy_audit", "plan_id", "at"),)

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_copy_plans.id"))
    kind: Mapped[str] = mapped_column(String(16))
    command: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict] = mapped_column(JSONB)
    at: Mapped[int] = mapped_column(BigInteger)
