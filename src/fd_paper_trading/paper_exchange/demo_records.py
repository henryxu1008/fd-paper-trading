"""Durable, owner-scoped OKX Demo reviews and independently observed receipts."""
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Index, String, select, text
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import access
from .venue_adapter import DEFAULT_SPOT, Site
from .execution import TERMINAL

PROOF_LIFETIME = 30 * 86400


class DemoRun(ExchangeBase):
    __tablename__ = "exchange_demo_rehearsals"
    __table_args__ = (
        Index("ix_demo_user_time", "user_id", "started_at"),
        Index("uq_demo_in_progress", "user_id", unique=True,
              postgresql_where=text("started_at IS NOT NULL AND finished_at IS NULL")),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_id: Mapped[UUID]
    binding: Mapped[str] = mapped_column(String(64))
    proposal: Mapped[dict] = mapped_column(JSONB)
    invalidated: Mapped[bool] = mapped_column(default=False)
    started_at: Mapped[int | None] = mapped_column(BigInteger)
    observed_at: Mapped[int | None] = mapped_column(BigInteger)
    cancel_at: Mapped[int | None] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    retry_at: Mapped[int | None] = mapped_column(BigInteger)

    def observe(self, operation, order):
        """Called under the order lock, in the same transaction as a validated receipt."""
        now = access.now()
        if operation == "fetch" and order.status == "open" and order.filled and Decimal(order.filled) == 0:
            self.observed_at = self.observed_at or now
        if operation == "cancel" and order.status == "cancel_pending" and self.observed_at:
            self.cancel_at = now
        if order.status in TERMINAL:
            self.finished_at = now
            self.retry_at = None

    def result(self, order):
        if self.finished_at is None:
            return "pending"
        if (not self.observed_at or not self.cancel_at or order is None
                or order.binding != self.binding or order.venue != "okx" or not order.venue_order_id
                or order.status != "canceled" or order.filled is None or Decimal(order.filled) != 0
                or order.symbol != self.proposal.get("symbol", DEFAULT_SPOT[0]) or order.side != "BUY"
                or self.proposal.get("quantity") != order.quantity or self.proposal.get("price") != order.price
                or not self.started_at <= self.observed_at <= self.cancel_at <= self.finished_at):
            return "failed"
        valid = not self.invalidated and 0 <= access.now() - self.finished_at < PROOF_LIFETIME
        return "passed" if valid else "expired"

    def public(self, order):
        return dict(request_id=self.request_id, site=self.proposal.get("site", Site.GLOBAL.value),
                    symbol=self.proposal.get("symbol", DEFAULT_SPOT[0]),
                    started_at=self.started_at, observed_at=self.observed_at,
                    cancel_at=self.cancel_at, finished_at=self.finished_at, result=self.result(order),
                    expires_at=self.finished_at + PROOF_LIFETIME if self.finished_at else None,
                    status=order.status if order else "unknown", filled=order.filled if order else None,
                    price=self.proposal["price"], quantity=self.proposal["quantity"])


async def latest(db, uid):
    from .connections import SandboxOrder

    run = await db.scalar(select(DemoRun).where(
        DemoRun.user_id == uid, DemoRun.started_at.is_not(None),
    ).order_by(DemoRun.started_at.desc(), DemoRun.finished_at.desc().nulls_first(), DemoRun.request_id.desc())
        .limit(1).execution_options(populate_existing=True))
    if not run:
        return None
    order = await db.get(SandboxOrder, (uid, run.request_id), populate_existing=True)
    return run.public(order)
