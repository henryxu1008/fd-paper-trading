"""Revisioned per-user settings on the primary database, independent of trading state."""
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from .models import MobileQuickPreference, NotificationPreference


async def save_revision(db: AsyncSession, table: type[MobileQuickPreference] | type[NotificationPreference],
                        user_id: UUID, *, owner: UUID, revision: int, **fields) -> dict:
    if owner != user_id:
        raise APIError("account_changed", "Reload the active account", 409)
    values = dict(revision=revision + 1, **fields)
    # The primary key arbitrates concurrent first writes. Subsequent edits
    # lock only the corresponding settings row and compare its revision in SQL.
    if revision == 0:
        stmt = insert(table).values(user_id=user_id, **values).on_conflict_do_nothing()
    else:
        stmt = update(table).where(table.user_id == user_id, table.revision == revision).values(**values)
    if await db.scalar(stmt.returning(table.revision)) is None:
        raise APIError("preferences_changed", "Reload the latest preferences", 409)
    await db.commit()
    return values


async def quick(db: AsyncSession, user_id: UUID) -> dict:
    row = await db.get(MobileQuickPreference, user_id)
    if row is None:
        return dict(owner=user_id, revision=0, symbols=[], amounts=["50", "100", "250"])
    return dict(owner=user_id, revision=row.revision, symbols=row.symbols, amounts=row.amounts)
