"""Coalesce a simple spot posting within its existing SQLAlchemy transaction.

Build values from the domain's staged rows, without reimplementing fills,
fees, ledger facts or notification rules. Complex postings retain the
ordinary unit of work.
"""
from sqlalchemy import bindparam, inspect, select, text, true
from sqlalchemy.orm.attributes import set_committed_value

from .models import Entry, Holding, Message, Trade, Wallet
from .writer_epoch import LOCK_SQL, WriterSession, unavailable


def _fields(table, prefix, *, omit=()):
    return {c.name: bindparam(prefix + c.name, type_=c.type) for c in table.columns if c.name not in omit}


_trade, _entry, _message = Trade.__table__, Entry.__table__, Message.__table__
_created = _fields(_trade, "t_")
_receipt = _fields(_entry, "e_", omit={"trade_id"})
_event = _fields(_message, "m_", omit={"id"})
_cancelled = ("status", "collateral", "finished_at")
_wallet, _holding = Wallet.__table__, Holding.__table__
_inventory = _fields(_holding, "h_", omit={"user_id", "symbol"})
_liquidity = bindparam("w_liquidity", type_=_wallet.c.liquidity.type)


def _statement(*, cancel=False, fill=False, first=False, fenced=False):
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
    if fill:
        balance = balance.values(liquidity=_liquidity)
    booked = balance.returning(_wallet.c.user_id).cte("posted_wallet")
    # A fill can either open a holding or adjust the row read after locking.
    # Never upsert: unexpected presence/absence must abort the transaction.
    changed = posted.join(booked, true())
    if fill:
        owner, symbol = _receipt["user_id"], _created["symbol"]
        if first:
            position = _holding.insert().values(user_id=owner, symbol=symbol, **_inventory)
        else:
            position = (_holding.update().where(_holding.c.user_id == owner, _holding.c.symbol == symbol)
                        .values(_inventory))
        changed = changed.join(position.returning(_holding.c.user_id).cte("posted_position"), true())
    # A missing RETURNING row anywhere blocks the receipt and aborts the transaction.
    values = select(*_receipt.values(), posted.c.id).select_from(changed)
    if fenced:
        # A stale epoch suppresses RETURNING. The caller must roll back the
        # whole transaction including the data-changing CTEs in that case.
        values = values.where(text(f"EXISTS ({LOCK_SQL})"))
    stmt = _entry.insert().from_select([*_receipt, "trade_id"], values).returning(_entry.c.sequence)
    if fill:
        stmt = stmt.add_cte(_message.insert().values(_event).cte("notification"))
    return stmt


_HOLD = _statement()
_FILL = _statement(fill=True)
_OPEN = _statement(fill=True, first=True)
_CANCEL = _statement(cancel=True)
_FENCED = {
    _HOLD: _statement(fenced=True),
    _FILL: _statement(fill=True, fenced=True),
    _OPEN: _statement(fill=True, first=True, fenced=True),
    _CANCEL: _statement(cancel=True, fenced=True),
}


def _values(row, fields):
    return {bind.key: getattr(row, key) for key, bind in fields.items()}


async def post_single_spot(session, wallet: Wallet, entry: Entry, holding: Holding | None) -> None:
    """Use only in a fresh HTTP command session immediately before commit."""
    if "stage_spot_owner" not in session.info:
        return  # Only a dedicated command session may opt into Core posting.
    pending, dirty = session.new, session.dirty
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
        if row is trade or row is entry or (row is holding and entry.kind in ("BUY", "SELL")):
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
            or wallet not in dirty):
        return
    # Do not rewrite unrelated wallet state or a potentially large, unchanged
    # depth map when a limit rests or a cancellation releases funds.
    wallet_keys = ("available", "sequence", "liquidity") if notification is not None else ("available", "sequence")
    # SQLAlchemy tracks the original value of every instrumented
    # assignment. Conservatively fall back even on a reverted assignment,
    # instead of materializing AttributeState/history for all mapped fields.
    if set(inspect(wallet).committed_state).difference(wallet_keys):
        return
    if cancel:
        if (trade not in dirty or trade.status != "CANCELLED"
                or set(inspect(trade).committed_state).difference(_cancelled)):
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
        if (holding is None or holding.user_id != entry.user_id or holding.symbol != trade.symbol
                or (holding not in pending and holding not in dirty)):
            return
        if holding in pending:
            statement = _OPEN
        params.update(_values(holding, _inventory))
        params.update(_values(notification, _event))
        params[_liquidity.key] = wallet.liquidity
    writer = session.sync_session
    fenced = isinstance(writer, WriterSession) and writer.guarded
    if fenced:
        params["writer_lease"] = writer.check_writer()
        statement = _FENCED[statement]
    with session.no_autoflush:
        if await session.scalar(statement, params) != entry.sequence:
            if fenced:
                raise unavailable()
            raise RuntimeError("Spot posting did not record the expected receipt")
    if fenced:
        writer.locked_transaction = writer.get_transaction()
    if (stage := session.info["stage_spot_owner"]) is not None:
        stage(session.sync_session, wallet.user_id)
    if all(
        row is wallet or (cancel and row is trade) or (notification is not None and row is holding)
        for row in dirty
    ):
        # Only these rows were staged, all written by Core. A resting
        # SELL or its cancellation can have an extra inventory change:
        # never detach such a row before the remaining ORM flush.
        session.expunge_all()
        return
    # Only detach the posted rows. Leave other changes to the unit of work.
    for key in wallet_keys:
        set_committed_value(wallet, key, getattr(wallet, key))
    session.expunge(entry)
    if notification is not None:
        session.expunge(notification)
        session.expunge(holding)
    if cancel:
        for key in _cancelled:
            set_committed_value(trade, key, getattr(trade, key))
    else:
        session.expunge(trade)
