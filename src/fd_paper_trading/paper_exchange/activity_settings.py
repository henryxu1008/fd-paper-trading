"""Enrollment and reward switches shared by commands and the operations desk."""
from sqlalchemy import BigInteger, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase


class Settings(ExchangeBase):
    __tablename__ = "exchange_operations"
    __table_args__ = (CheckConstraint("id = 1"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    enrollment_open: Mapped[bool]
    claims_open: Mapped[bool]
    revision: Mapped[int] = mapped_column(BigInteger)


async def switches(db):
    # A claim or enrollment that observed the old switch must commit before an
    # operator can close it. Multiple readers can proceed in parallel.
    return await db.get(Settings, 1, with_for_update={"read": True}, populate_existing=True)
