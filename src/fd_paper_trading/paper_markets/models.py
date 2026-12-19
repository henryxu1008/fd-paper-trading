"""Append-only timestamps/prices issued by the local perpetual simulator."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Index, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import LocalExerciseBase
from ..persistence.models import User


class ExerciseMarketTick(LocalExerciseBase):
    __tablename__ = "paper_market_btc_ticks"
    __table_args__ = (
        UniqueConstraint("user_id", "event_key", name="paper_market_btc_unique_event"),
        Index("paper_market_btc_time", "user_id", "observed_at", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), index=True)
    event_key: Mapped[str] = mapped_column(String(90))
    scenario: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal] = mapped_column(Numeric(24, 8))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
