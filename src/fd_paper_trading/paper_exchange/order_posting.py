"""Coalesce a simple spot posting within its existing SQLAlchemy transaction.

Build values from the domain's staged rows, without reimplementing fills,
fees, ledger facts or notification rules. Inventory and complex postings
remain in the ordinary unit of work.
"""
from sqlalchemy import bindparam, inspect, select, true
from sqlalchemy.orm.attributes import flag_dirty, set_committed_value

from .models import Entry, Holding, Message, Trade, Wallet


def _fields(table, prefix, *, omit=()):
    return {c.name: bindparam(prefix + c.name, type_=c.type) for c in table.columns if c.name not in omit}


_trade, _entry, _message = Trade.__table__, Entry.__table__, Message.__table__
_created = _fields(_trade, "t_")
_receipt = _fields(_entry, "e_", omit={"trade_id"})
_event = _fields(_message, "m_", omit={"id"})
_cancelled = ("status", "collateral", "finished_at")
_wallet = Wallet.__table__
_liquidity = bindparam("w_liquidity", type_=_wallet.c.liquidity.type)


def _statement(*, cancel=False, notify=False):
    if cancel:
        change = (_trade.update().where(_trade.c.user_id == _receipt["user_id"],
                                        _trade.c.id == _created["id"], _trade.c.status == "PENDING")
                  .values({k: _created[k] for k in _cancelled}))
    else:
        change = _trade.insert().values(_created)
    posted = change.returning(_trade.c.id).cte("posted_order")
    # The wallet was locked before validation. Require its exact predecessor
    # and use the same binds as the immutable balance and sequence below.
    balance = _wallet.update().where(
        _wallet.c.user_id == _receipt["user_id"], _wallet.c.sequence == _receipt["sequence"] - 1,
    ).values(available=_receipt["balance"], sequence=_receipt["sequence"])
    if notify:
        balance = balance.values(liquidity=_liquidity)
    booked = balance.returning(_wallet.c.user_id).cte("posted_wallet")
    # Either missing RETURNING row aborts the entire transaction.
    values = select(*_receipt.values(), posted.c.id).select_from(posted.join(booked, true()))
    stmt = _entry.insert().from_select([*_receipt, "trade_id"], values).returning(_entry.c.sequence)
    if notify:
        stmt = stmt.add_cte(_message.insert().values(_event).cte("notification"))
    return stmt


_HOLD = _statement()
_FILL = _statement(notify=True)
_CANCEL = _statement(cancel=True)


def _values(row, fields):
    return {bind.key: getattr(row, key) for key, bind in fields.items()}


async def post_single_spot(session, wallet: Wallet, entry: Entry) -> None:
    """Use only in a fresh HTTP command session immediately before commit."""
    pending = session.new
    if entry not in pending or session.deleted or session.in_nested_transaction():
        return
    trade = entry.trade
    if not trade or trade.product != "spot" or entry.trade_id != trade.id:
        return
    cancel = entry.kind == "CANCEL"
    if not cancel and entry.kind not in ("BUY", "SELL", "HOLD"):
        return
    # Partial fills, plans, due settlements, multiple receipts and any other
    # staged rows take the normal flush path. No other owner's data is grouped.
    notification = None
    for row in pending:
        if row is trade or row is entry or isinstance(row, Holding):
            continue
        if (isinstance(row, Message) and notification is None and row.user_id == entry.user_id
                and row.id is None and row.detail.get("sequence") == entry.sequence):
            notification = row
        else:
            return
    if (entry.kind in ("BUY", "SELL")) != (notification is not None):
        return
    if (trade.user_id != entry.user_id or wallet.user_id != entry.user_id
            or wallet.sequence != entry.sequence or wallet.available != entry.balance
            or wallet not in session.dirty):
        return
    # Do not rewrite unrelated wallet state or a potentially large, unchanged
    # depth map when a limit rests or a cancellation releases funds.
    wallet_keys = ("available", "sequence", "liquidity") if notification is not None else ("available", "sequence")
    if any(a.history.has_changes() for a in inspect(wallet).attrs if a.key not in wallet_keys):
        return
    if cancel:
        if (trade not in session.dirty or trade.status != "CANCELLED"
                or any(a.history.has_changes() for a in inspect(trade).attrs if a.key not in _cancelled)):
            return
        params = {_created[k].key: getattr(trade, k) for k in ("id", *_cancelled)}
        statement = _CANCEL
    elif trade in pending:
        params = _values(trade, _created)
        statement = _HOLD if notification is None else _FILL
    else:
        return
    params.update(_values(entry, _receipt))
    if notification is not None:
        params.update(_values(notification, _event))
        params[_liquidity.key] = wallet.liquidity
    connection = await session.connection()
    if await connection.scalar(statement, params) != entry.sequence:
        raise RuntimeError("Spot posting did not record the expected receipt")
    # Keep the wallet in the flush event for after-commit invalidation,
    # including reservations with no inventory change and no other ORM writes.
    for key in wallet_keys:
        set_committed_value(wallet, key, getattr(wallet, key))
    flag_dirty(wallet)
    session.expunge(entry)
    if notification is not None:
        session.expunge(notification)
    if cancel:
        for key in _cancelled:
            set_committed_value(trade, key, getattr(trade, key))
    else:
        session.expunge(trade)
