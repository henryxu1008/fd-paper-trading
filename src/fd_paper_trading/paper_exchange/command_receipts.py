"""Immutable receipts for committed paper commands, independent of the live order state."""
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import ForeignKey, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from .models import Entry, Wallet


class ClosedCommand(ExchangeBase):
    """Owner-scoped terminal withdrawal, never a simulated cash movement."""
    __tablename__ = "exchange_closed_commands"
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)


async def resolve(session: AsyncSession, owner: UUID, request_id: UUID) -> dict:
    # The interactive principal has locked the user, excluding concurrent
    # wallet enrollment. Existing commands lock the wallet before reading
    # their receipt. Take that same lock and THEN read a fresh snapshot.
    await session.scalar(select(Wallet.user_id).where(Wallet.user_id == owner).with_for_update())
    entry = await lookup(session, owner, request_id)
    if entry is None:
        await session.execute(insert(ClosedCommand).values(
            user_id=owner, request_id=request_id).on_conflict_do_nothing())
    result = status(owner, request_id, entry)
    await session.commit()
    return dict(result, closed=True)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Bounded projection of the fields consumed by status and replay."""
    trade_id: UUID | None
    request_id: UUID
    sequence: int
    kind: str
    detail: dict
    intent: dict | None


async def lookup(session: AsyncSession, owner: UUID, request_id: UUID) -> Entry | None:
    # Never synchronize a wallet, settle a position, or create an account on a lookup.
    return await session.scalar(select(Entry).where(Entry.user_id == owner, Entry.request_id == request_id))


def status(owner: UUID, request_id: UUID, entry: Entry | Snapshot | None) -> dict:
    return dict(owner_id=owner, request_id=request_id,
                result=receipt(entry, replayed=True) if entry else None)


def verify_intent(entry: Entry | Snapshot, intent: dict) -> None:
    if entry.intent != intent:
        raise APIError("idempotency_conflict", "Request ID already belongs to another action", 409)


def receipt(entry: Entry | Snapshot, *, replayed: bool) -> dict:
    detail = entry.detail or {}
    reference = entry.trade_id or detail.get("copy_id") or entry.request_id
    if detail.get("parent_id") and (detail.get("plan") or {}).get("time_in_force"):
        reference = detail["parent_id"]
    return {"replayed": replayed, "id": str(reference), "sequence": entry.sequence,
            "event": entry.kind, "execution": entry.detail}
