"""Order history projections and append-only evidence committed with the source order."""
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Index, String, cast, func, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access
from .order_receipts import TERMINAL


def visible_orders(order, scoped):
    """Keep every outstanding order reachable before the 30 newest terminal orders."""
    newest = (order.created_at.desc(), order.request_id.desc())
    terminal = order.status.in_(TERMINAL)
    recent = scoped.with_only_columns(order.request_id).where(terminal).order_by(*newest).limit(30)
    # A cancellation can settle between two SELECTs at READ COMMITTED. Use a
    # single snapshot so the same order cannot appear in both groups.
    return scoped.where(or_(~terminal, order.request_id.in_(recent))).order_by(
        terminal, *newest,
    ).execution_options(populate_existing=True)


class OrderChange(ExchangeBase):
    __tablename__ = "exchange_venue_order_changes"
    __table_args__ = (Index("ix_venue_order_changes", "owner", "origin", "reference", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    origin: Mapped[str] = mapped_column(String(10))
    reference: Mapped[str] = mapped_column(String(64))
    venue: Mapped[str] = mapped_column(String(8))
    site: Mapped[str] = mapped_column(String(8))
    account: Mapped[str | None] = mapped_column(String(32))
    operation: Mapped[str] = mapped_column(String(16))
    at: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    filled: Mapped[str | None] = mapped_column(String(50))
    venue_order_id: Mapped[str | None] = mapped_column(String(64))

    def public(self):
        return {name: getattr(self, name) for name in ("at", "operation", "status", "filled", "venue_order_id")}


def imported_ref(event):
    # A legacy import may have no local request ID or current configuration.
    # Use the complete event primary key without exposing the account binding.
    if isinstance(event.user_id, UUID):
        return sha256(f"{event.user_id}/{event.binding}/{event.event_key}".encode()).hexdigest()
    key = cast(event.user_id, String) + "/" + event.binding + "/" + event.event_key
    return func.encode(func.sha256(func.convert_to(key, "UTF8")), "hex")


def _amount(filled):
    # Wire precision can vary between REST, stream and repeated observations.
    # A missing cumulative quantity is not an observed zero.
    return Decimal(filled) if filled is not None else None


def imported_state(data):
    return data["status"], _amount(data.get("filled"))


def imported_change(db, account, event, before, *, missing=False):
    data = event.data
    if data["kind"] != "order" or before == imported_state(data):
        return
    db.add(OrderChange(
        owner=account.owner, origin="imported", reference=imported_ref(event),
        account=account.id, venue=account.venue, site=account.site, venue_order_id=data["id"],
        at=access.now() if before else event.at, operation="gap" if missing else "sync",
        status=data["status"], filled=data.get("filled"),
    ))


def state_of(row):
    return row.status, _amount(row.filled), row.venue_order_id


def record(db, row, adapter, operation, account=None):
    db.add(OrderChange(
        owner=row.user_id if adapter.demo else row.owner, origin="demo" if adapter.demo else "live",
        reference=str(row.request_id), venue=adapter.venue, site=adapter.site, account=account,
        operation=operation, at=access.now(), status=row.status, filled=row.filled, venue_order_id=row.venue_order_id,
    ))


async def reconcile(db, row, adapter, operation, before, *, failed=False, account=None):
    # Polls, retries and overlapping stream notifications must not manufacture
    # transitions. Log one failed observation and its eventual recovery.
    if before == state_of(row):
        last = await db.scalar(select(OrderChange.operation).where(
            OrderChange.owner == (row.user_id if adapter.demo else row.owner),
            OrderChange.origin == ("demo" if adapter.demo else "live"),
            OrderChange.reference == str(row.request_id),
        ).order_by(OrderChange.id.desc()).limit(1))
        if last and (last == "unverified") == failed:
            return
    record(db, row, adapter, "unverified" if failed else operation, account)
