"""Persistent live order, plan and authority records without transport or dispatch logic."""
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, String, select, text
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import access


class Control(ExchangeBase):
    __tablename__ = "exchange_venue_controls"
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    permit: Mapped[str | None] = mapped_column(String(64))
    keys_version: Mapped[str | None] = mapped_column(String(64))
    keys_checked_at: Mapped[int | None] = mapped_column(BigInteger)
    epoch: Mapped[UUID] = mapped_column(default=uuid4)
    halted: Mapped[bool] = mapped_column(default=False)


class VenueAudit(ExchangeBase):
    __tablename__ = "exchange_venue_audit"
    __table_args__ = (Index("ix_venue_audit_owner", "owner", "binding", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    binding: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(60))
    at: Mapped[int] = mapped_column(BigInteger, default=access.now)
    request_id: Mapped[UUID | None]
    diagnosis: Mapped[dict | None] = mapped_column(JSONB)


class VenueOrder(ExchangeBase):
    __tablename__ = "exchange_venue_orders"
    __table_args__ = (Index("ix_venue_order_day", "owner", "binding", "created_at"),)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    binding: Mapped[str] = mapped_column(String(64))
    plan_id: Mapped[UUID | None] = mapped_column(index=True)
    client_id: Mapped[str] = mapped_column(String(32), unique=True)
    venue_order_id: Mapped[str | None] = mapped_column(String(64))
    fields: Mapped[dict] = mapped_column(JSONB)
    routing: Mapped[dict | None] = mapped_column(JSONB)
    notional: Mapped[Decimal] = mapped_column(Numeric(38, 8))
    status: Mapped[str] = mapped_column(String(16))
    filled: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[int] = mapped_column(BigInteger)
    busy_until: Mapped[int] = mapped_column(BigInteger, default=0)
    # Every worker lease needs a new fence. A no-op read must not expire
    # the terms being reviewed in a user's confirmation dialog.
    revision: Mapped[int] = mapped_column(BigInteger, default=0)
    review_revision: Mapped[int | None] = mapped_column(BigInteger)

    @property
    def terms_version(self):
        return self.revision if self.review_revision is None else self.review_revision

    def links(self):
        return {key: value for key, value in (self.routing or {}).items()
                if key in ("group_id", "member", "peer", "pending", "amended")}

    def public(self):
        return {**self.fields, **self.links(), "revision": self.terms_version,
                "reserved_notional": format(self.notional, ".8f"),
                "request_id": self.request_id, "client_id": self.client_id,
                "venue_order_id": self.venue_order_id, "plan_id": self.plan_id, "filled": self.filled,
                "status": self.status, "created_at": self.created_at}


class Plan(ExchangeBase):
    __tablename__ = "exchange_venue_plans"
    __table_args__ = (
        Index("uq_venue_plan_active", "owner", "binding", "source_id",
              unique=True, postgresql_where=text("status <> 'exited'")),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    binding: Mapped[str] = mapped_column(String(64))
    source_id: Mapped[UUID]
    epoch: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(12))
    symbol: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12))
    budget: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    inventory_floor: Mapped[Decimal | None] = mapped_column(Numeric(52, 24))
    source_release: Mapped[UUID | None]
    grant_id: Mapped[UUID] = mapped_column(server_default=text("gen_random_uuid()"))
    used: Mapped[Decimal] = mapped_column(Numeric(18, 8), default=0)
    cursor: Mapped[int] = mapped_column(BigInteger)


class Amendment(ExchangeBase):
    __tablename__ = "exchange_venue_amendments"
    __table_args__ = (Index("ix_venue_amendment_history", "owner", "target", "revision"),)

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    target: Mapped[UUID]
    revision: Mapped[int] = mapped_column(BigInteger)
    previous: Mapped[dict] = mapped_column(JSONB)
    proposed: Mapped[dict] = mapped_column(JSONB)
    at: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    resolved_at: Mapped[int | None] = mapped_column(BigInteger)

    def public(self):
        return dict(request_id=self.request_id, previous=self.previous, proposed=self.proposed, at=self.at,
                    status=self.status, resolved_at=self.resolved_at)


class VenueDay(ExchangeBase):
    __tablename__ = "exchange_venue_days"

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    opened_at: Mapped[int] = mapped_column(BigInteger)
    through: Mapped[int] = mapped_column(BigInteger)
    observed_from: Mapped[int | None] = mapped_column(BigInteger)
    cash_through: Mapped[int | None] = mapped_column(BigInteger)
    opening: Mapped[dict] = mapped_column(JSONB)
    boundary: Mapped[dict | None] = mapped_column(JSONB)
    closing: Mapped[dict] = mapped_column(JSONB)
    lines: Mapped[list] = mapped_column(JSONB)
    points: Mapped[list] = mapped_column(JSONB)
    gaps: Mapped[list] = mapped_column(JSONB, default=list)
    count: Mapped[int]
    blocked: Mapped[bool]
    issues: Mapped[list] = mapped_column(JSONB)
    ticket_id: Mapped[int | None]


class VenuePosting(ExchangeBase):
    __tablename__ = "exchange_venue_postings"
    __table_args__ = (Index("ix_venue_posting_day", "owner", "binding", "day", "at", "event_key"),)

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(112), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    # NULL = included in the opening. Negative values await settlement evidence.
    day: Mapped[int | None]
    data: Mapped[dict] = mapped_column(JSONB)


def scoped(model, a):
    return select(model).where(model.owner == a.owner, model.binding == a.binding)


_REFUSALS = frozenset((
    "stale", "disabled", "limit", "conflict", "unavailable", "auth", "permissions", "restricted",
    "unsupported", "risk", "unconfirmed", "rejected",
))
_RISKS = frozenset((
    "daily", "gross", "drawdown", "pending", "auto", "order_count", "membership", "uncertain",
    "stale", "no_accounts", "circuit", "recovery", "unpriced", "margin",
))


def risk_codes(error):
    return sorted(_RISKS.intersection(error.risks)) if error.code in ("limit", "risk") else []


def audit(db, account, action, request_id=None, *, refusal=None):
    # Store only local categorical evidence with the transaction that blocked
    # execution. Never persist an exception message, upstream payload or key.
    diagnosis = None
    if refusal:
        diagnosis = dict(reason=refusal.code if refusal.code in _REFUSALS else "no_evidence",
                         risks=risk_codes(refusal))
    db.add(VenueAudit(owner=account.owner, binding=account.binding, action=action, request_id=request_id,
                      at=access.now(), diagnosis=diagnosis))
