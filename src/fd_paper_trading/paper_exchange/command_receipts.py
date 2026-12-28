"""Immutable receipts for committed paper commands, independent of the live order state."""
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from .models import Entry


async def lookup(session: AsyncSession, owner: UUID, request_id: UUID) -> Entry | None:
    # Never synchronize a wallet, settle a position, or create an account on a lookup.
    return await session.scalar(select(Entry).where(Entry.user_id == owner, Entry.request_id == request_id))


def status(owner: UUID, request_id: UUID, entry: Entry | None) -> dict:
    return dict(owner_id=owner, request_id=request_id,
                result=receipt(entry, replayed=True) if entry else None)


def verify_intent(entry: Entry, intent: dict) -> None:
    if entry.intent != intent:
        raise APIError("idempotency_conflict", "Request ID already belongs to another action", 409)


def receipt(entry: Entry, *, replayed: bool) -> dict:
    detail = entry.detail or {}
    reference = entry.trade_id or detail.get("copy_id") or entry.request_id
    if detail.get("parent_id") and (detail.get("plan") or {}).get("time_in_force"):
        reference = detail["parent_id"]
    return {"replayed": replayed, "id": str(reference), "sequence": entry.sequence,
            "event": entry.kind, "execution": entry.detail}
