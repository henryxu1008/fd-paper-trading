"""Persisted account evidence shared by admission, statements and sync orchestration."""
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Index, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import access


class VenueSnapshot(ExchangeBase):
    __tablename__ = "exchange_venue_snapshots"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    read_key: Mapped[str | None] = mapped_column(String(64))
    synced_at: Mapped[int | None] = mapped_column(BigInteger)
    cursor: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(BigInteger)
    busy_until: Mapped[int | None] = mapped_column(BigInteger)
    data: Mapped[dict] = mapped_column(JSONB)


class VenueEvent(ExchangeBase):
    __tablename__ = "exchange_venue_events"
    __table_args__ = (Index("ix_venue_history_time", "user_id", "binding", "at"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(112), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[dict] = mapped_column(JSONB)
    opening_fill: Mapped[dict | None] = mapped_column(JSONB)


async def anchor_partial_orders(db, account, opening):
    """Freeze only signed, strictly pre-opening observations of existing orders.

    This amount is evidence about earlier executions, never a synthetic fill,
    commission, tradable inventory or cash movement.
    """
    rows = await db.scalars(select(VenueEvent).where(
        VenueEvent.user_id == account.owner, VenueEvent.binding == account.binding,
        VenueEvent.data["kind"].astext == "order", VenueEvent.data["status"].astext == "partial",
        VenueEvent.at < opening, VenueEvent.opening_fill["filled"].astext.is_(None),
    ))
    for row in rows:
        data = row.data
        if (data.get("side") and data.get("filled") and data.get("quantity")
                and 0 < Decimal(data["filled"]) < Decimal(data["quantity"])):
            row.opening_fill = dict(at=row.at, side=data["side"], filled=data["filled"])
    await db.flush()


def unresolved():
    return ((VenueEvent.data["kind"].astext == "order")
            & VenueEvent.data["status"].astext.in_(("open", "partial", "unknown")))


async def invalidate_fill(db, account):
    """An execution acknowledgement invalidates the pre-fill balance immediately."""
    row = await db.get(VenueSnapshot, (account.owner, account.binding), with_for_update=True, populate_existing=True)
    if row and row.data.get("matched"):
        row.data = dict(row.data, matched=False, changes=["resync_fill"])


async def latest(db: AsyncSession, account) -> dict | None:
    row = await db.get(VenueSnapshot, (account.owner, account.binding), populate_existing=True)
    return snapshot_view(account, row)


def snapshot_view(account, row) -> dict | None:
    if row is None:
        return None
    snapshot = dict(synced_at=row.synced_at, **row.data)
    snapshot.pop("restore_profile", None)
    snapshot.pop("restore_clean", None)
    if row.busy_until:
        snapshot.pop("catching_up", None)
        snapshot.update(matched=False, complete=False, changes=["syncing" if row.busy_until > access.now() else "sync_failed"])
    elif row.read_key and row.read_key != account.key_id():
        snapshot.pop("catching_up", None)
        snapshot.update(matched=False, complete=False, changes=["configuration_changed"])
    if snapshot.get("matched") and not snapshot.get("ledger"):
        snapshot.update(matched=False, changes=["statement_required"])
    return snapshot
