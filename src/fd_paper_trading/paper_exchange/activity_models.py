"""Activity records shared by governance commands and read-only aggregates."""
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import User


class Bulletin(ExchangeBase):
    __tablename__ = "exchange_bulletins"
    __table_args__ = (CheckConstraint("kind IN ('activity', 'announcement')"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(String(1000))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    published: Mapped[bool]
    revision: Mapped[int] = mapped_column(BigInteger)


class Participation(ExchangeBase):
    __tablename__ = "exchange_activity_members"
    __table_args__ = (UniqueConstraint("user_id", "request_id"),)
    activity_id: Mapped[int] = mapped_column(ForeignKey(Bulletin.id), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID]
    revision: Mapped[int] = mapped_column(BigInteger)
    joined: Mapped[int] = mapped_column(BigInteger, index=True)
