"""Read the command inputs in the statement immediately following the wallet lock."""

from uuid import UUID

from sqlalchemy import and_, bindparam, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, make_transient_to_detached

from ..errors import APIError
from .command_receipts import ClosedCommand, Snapshot
from .discipline import Discipline
from .models import Entry, Holding, Trade, Wallet
from .rules import ACTIVE


# Keep the locking SELECT separate. With READ COMMITTED, a waiter needs a
# fresh snapshot to see the winning command's receipt and inventory changes.
_owner = bindparam("owner")
# The status list is fixed. Avoid an expanding IN parameter and SQL string
# rewrite on every execution, while keeping the enum values bound.
_statuses = tuple(bindparam(None, status) for status in ACTIVE)
_active = select(
    Trade, func.row_number().over(order_by=(Trade.created_at, Trade.id)).label("position"),
).where(Trade.user_id == _owner, Trade.status.in_(_statuses)).subquery()
_order = aliased(Trade, _active)
# Yield one row even for a wallet with no orders. Attach the unique
# lookups to the first row only, never repeat a large receipt for every lot.
_first = or_(_active.c.position.is_(None), _active.c.position == 1)
_statement = (
    # Only orders and inventory participate in the unit of work. Avoid
    # building identity-map loaders for optional, read-only lookups.
    select(Entry.trade_id, Entry.request_id, Entry.sequence, Entry.kind, Entry.detail, Entry.intent,
           Discipline.user_id.label("policy_owner"), Discipline.version, Discipline.max_orders,
           Discipline.max_loss, Discipline.cooldown_until,
           select(ClosedCommand.request_id).where(
               ClosedCommand.user_id == _owner, ClosedCommand.request_id == bindparam("request")
           ).scalar_subquery().label("withdrawn"), _order, Holding)
    .select_from(select(1).subquery()).outerjoin(_active, true())
    .outerjoin(Entry, and_(_first, Entry.user_id == _owner, Entry.request_id == bindparam("request")))
    .outerjoin(Discipline, and_(_first, Discipline.user_id == _owner))
    .outerjoin(Holding, and_(_first, Holding.user_id == _owner, Holding.symbol == bindparam("inventory")))
    .order_by(_active.c.position)
    .execution_options(populate_existing=True)
)


def _attach(db, model, columns, row):
    # Read by column identity, including NULLs, independent of the order of
    # mapped attributes. Attach clean persistent rows, never pending INSERTs.
    result = model(**{field.key: row._mapping[columns[field.key]] for field in model.__table__.columns})
    make_transient_to_detached(result)
    db.add(result)
    return result


_holding = Holding.__table__.c


async def load(db: AsyncSession, owner: UUID, request: UUID, symbol: str | None):
    params = {"owner": owner, "request": request, "inventory": symbol}
    isolated = ("stage_spot_owner" in db.info and len(db.identity_map) == 1
                and db.identity_key(Wallet, owner) in db.identity_map
                and not db.dirty and not db.new and not db.deleted)
    if isolated:
        # An isolated command with just its locked wallet can skip both ORM
        # loader trees. The same connection still takes a fresh snapshot.
        connection = await db.connection()
        rows = (await connection.execute(_statement, params)).all()
    else:
        rows = (await db.execute(_statement, params)).all()
    first = rows[0]
    if first.withdrawn is not None:
        raise APIError("command_closed", "This request was closed without execution", 409)
    if isolated:
        active = [_attach(db, Trade, _active.c, row) for row in rows if row._mapping[_active.c.id] is not None]
        holding = _attach(db, Holding, _holding, first) if first._mapping[_holding.user_id] is not None else None
    else:
        active = [row[-2] for row in rows if row[-2] is not None]
        holding = first[-1]
    previous = Snapshot(*first[:6]) if first.request_id is not None else None
    policy = None
    if first.policy_owner is not None:
        policy = Discipline(user_id=owner, version=first.version, max_orders=first.max_orders,
                            max_loss=first.max_loss, cooldown_until=first.cooldown_until)
    return active, previous, policy, holding
