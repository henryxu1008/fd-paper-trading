"""Read the command inputs in the statement immediately following the wallet lock."""

from uuid import UUID

from sqlalchemy import and_, bindparam, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from .discipline import Discipline
from .models import Entry, Holding, Trade
from .rules import ACTIVE


# Keep the locking SELECT separate. With READ COMMITTED, a waiter needs a
# fresh snapshot to see the winning command's receipt and inventory changes.
_owner = bindparam("owner")
_active = select(
    Trade, func.row_number().over(order_by=(Trade.created_at, Trade.id)).label("position"),
).where(Trade.user_id == _owner, Trade.status.in_(ACTIVE)).subquery()
_order = aliased(Trade, _active)
# Yield one row even for a wallet with no orders. Attach the three unique
# lookups to the first row only, never repeat a large receipt for every lot.
_first = or_(_active.c.position.is_(None), _active.c.position == 1)
_statement = (
    select(_order, Entry, Discipline, Holding)
    .select_from(select(1).subquery()).outerjoin(_active, true())
    .outerjoin(Entry, and_(_first, Entry.user_id == _owner, Entry.request_id == bindparam("request")))
    .outerjoin(Discipline, and_(_first, Discipline.user_id == _owner))
    .outerjoin(Holding, and_(_first, Holding.user_id == _owner, Holding.symbol == bindparam("inventory")))
    .order_by(_active.c.position)
    .execution_options(populate_existing=True)
)


async def load(db: AsyncSession, owner: UUID, request: UUID, symbol: str | None):
    rows = (await db.execute(_statement, {"owner": owner, "request": request, "inventory": symbol})).all()
    _, previous, policy, holding = rows[0]
    return [row[0] for row in rows if row[0] is not None], previous, policy, holding
