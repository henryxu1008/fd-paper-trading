"""Persistent state for the local, virtual BTC/USDT exercise only."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, JSON, Numeric, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import LocalExerciseBase
from ..persistence.models import Account, User

_MONEY = Numeric(24, 8)
_JSON = JSON().with_variant(JSONB, "postgresql")


class ExerciseWallet(LocalExerciseBase):
    __tablename__ = "paper_perp_wallets"
    __table_args__ = (
        CheckConstraint("available >= 0 AND reserved >= 0", name="paper_perp_wallet_nonnegative"),
        CheckConstraint("scenario IN ('RESET','UP','DOWN')", name="paper_perp_known_scenario"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    available: Mapped[Decimal] = mapped_column(_MONEY)
    reserved: Mapped[Decimal] = mapped_column(_MONEY)
    scenario: Mapped[str] = mapped_column(String(8))
    journal_sequence: Mapped[int]


class ExercisePosition(LocalExerciseBase):
    __tablename__ = "paper_perp_positions"
    __table_args__ = (
        CheckConstraint("side IN ('LONG','SHORT')", name="paper_perp_known_side"),
        CheckConstraint("quantity > 0 AND margin > 0 AND opening_fee >= 0", name="paper_perp_positive_position"),
        CheckConstraint("leverage IN (1,2,5,10)", name="paper_perp_known_leverage"),
    )

    # A single active position per user's separately funded USDT wallet.
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_perp_wallets.user_id"), primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Account.id))
    side: Mapped[str] = mapped_column(String(5))
    quantity: Mapped[Decimal] = mapped_column(_MONEY)
    leverage: Mapped[int]
    entry_price: Mapped[Decimal] = mapped_column(_MONEY)
    margin: Mapped[Decimal] = mapped_column(_MONEY)
    opening_fee: Mapped[Decimal] = mapped_column(_MONEY)
    trade_fee_rate: Mapped[Decimal] = mapped_column(_MONEY)
    maintenance_rate: Mapped[Decimal] = mapped_column(_MONEY)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExerciseReceipt(LocalExerciseBase):
    __tablename__ = "paper_perp_receipts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_perp_wallets.user_id"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Account.id))
    position_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(24))
    side: Mapped[str] = mapped_column(String(5))
    quantity: Mapped[Decimal] = mapped_column(_MONEY)
    price: Mapped[Decimal] = mapped_column(_MONEY)
    fee: Mapped[Decimal] = mapped_column(_MONEY)
    realized_pnl: Mapped[Decimal] = mapped_column(_MONEY)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExerciseJournal(LocalExerciseBase):
    __tablename__ = "paper_perp_journal"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_perp_wallets.user_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    amount: Mapped[Decimal] = mapped_column(_MONEY)
    balance_after: Mapped[Decimal] = mapped_column(_MONEY)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExerciseRequest(LocalExerciseBase):
    __tablename__ = "paper_perp_requests"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("paper_perp_wallets.user_id"), primary_key=True)
    client_request_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload: Mapped[dict] = mapped_column(_JSON)
    result: Mapped[dict] = mapped_column(_JSON)
