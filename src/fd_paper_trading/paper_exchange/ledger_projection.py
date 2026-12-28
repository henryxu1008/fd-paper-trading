"""Shared SQL grouping and receipt projection of committed paper ledger entries."""
from uuid import UUID

from sqlalchemy import Numeric, String, case, cast, func, literal, or_, select

from ..errors import APIError
from .account_context import AccountContext
from .ledger_facts import COPY_FILLS, number
from .models import Entry, Trade


def entry_record(entry: Entry, trade: Trade | None) -> dict:
    """Use immutable execution facts, falling back to the trade for older entries."""
    record = {
        "sequence": entry.sequence, "time": entry.occurred_at, "kind": entry.kind,
        "amount": number(entry.amount), "balance": number(entry.balance),
        "fee": number(entry.fee),
        "request_id": str(entry.request_id) if entry.request_id else None,
    }
    if trade:
        final = entry.kind in ("CLOSED", "EXPIRED", "LIQUIDATED")
        price = trade.exit_price if final else trade.entry_price
        if entry.kind in ("HOLD", "CANCEL"):
            price = trade.limit_price
        record.update(
            id=str(trade.id), product=trade.product, symbol=trade.symbol, side=trade.side,
            quantity=number(trade.quantity), price=number(price),
            realized_pnl=number(trade.realized_pnl) if final or entry.kind == "SELL" else None,
            limit_price=number(trade.limit_price), leverage=trade.leverage,
            strike=number(trade.strike), expires_at=trade.expires_at, created_at=trade.created_at,
            entry_price=None if entry.kind in ("HOLD", "CANCEL") else number(trade.entry_price),
            collateral=number(trade.collateral) if trade.product != "spot" else None,
        )
    record.update(entry.detail or {})
    return record


def ledger_events(exchange: AccountContext, *columns, symbol, product, source):
    # A copy plan is a cash sleeve. Only individual buy/sell executions represent orders.
    manual = Trade.id.is_not(None)
    copy = Entry.kind.in_(COPY_FILLS)
    origin = func.coalesce(Entry.detail["origin"].astext, "copy")
    sources = {"manual": manual, None: or_(manual, copy),
               **{kind: copy & (origin == kind) for kind in ("copy", "strategy", "trader", "bot")}}
    query = (
        select(*columns).select_from(Entry)
        .outerjoin(Trade, (Trade.id == Entry.trade_id) & (Trade.user_id == Entry.user_id))
        .where(Entry.user_id == exchange.user_id, sources[source])
    )
    if symbol:
        query = query.where(func.coalesce(Trade.symbol, Entry.detail["symbol"].astext) == symbol)
    if product:
        query = query.where(func.coalesce(Trade.product, Entry.detail["product"].astext) == product)
    return query


def manual_order_key():
    """Root id for one paper order across partial child executions."""
    return func.coalesce(Trade.plan["parent_id"].astext, cast(Trade.id, String))


def order_links(exchange, *columns, order_id=None, order_ids=None, **filters):
    # A partial GTC fill creates a child trade. The parent owns the residual and
    # the cancel endpoint. Group BEFORE paging so even late closes stay together.
    parent = Trade.plan["parent_id"].astext
    key = func.coalesce(manual_order_key(), literal("copy-") + cast(Entry.sequence, String))
    links = ledger_events(
        exchange, Entry.sequence, key.label("order_id"), Trade.status,
        ((Trade.plan["time_in_force"].astext == "IOC")
         & (cast(Entry.detail["remaining"].astext, Numeric) > 0)).label("ioc_partial"),
        case((parent.is_(None), func.coalesce(Trade.created_at, Entry.occurred_at))).label("created_at"),
        case((parent.is_(None), Trade.status)).label("root"), *columns, **filters,
    )
    if order_ids is not None:
        links = links.where(key.in_(order_ids))
    if order_id is not None:
        # A position or earlier receipt may identify a child fill. Resolve it
        # within the same owner and snapshot before selecting the full timeline.
        if order_id.startswith("copy-"):
            if not order_id.isascii() or not order_id[5:].isdecimal():
                raise APIError("not_found", "Order not found", 404)
        else:
            try:
                trade_id = UUID(order_id)
            except ValueError:
                raise APIError("not_found", "Order not found", 404) from None
            order_id = (
                select(manual_order_key())
                .where(Trade.user_id == exchange.user_id, Trade.id == trade_id)
                .correlate(None).scalar_subquery()
            )
        links = links.where(key == order_id)
    return links


def order_status(links):
    root = func.max(links.c.root)
    return case(
        (func.bool_or(links.c.ioc_partial), "PARTIAL"),
        ((root == "PENDING") & func.bool_or(links.c.root.is_(None)), "PARTIAL"),
        (root.in_(("PENDING", "CANCELLED")), root),
        (func.bool_or(links.c.status == "ACTIVE"), "ACTIVE"),
        (func.bool_or(links.c.status == "LIQUIDATED"), "LIQUIDATED"),
        else_=func.coalesce(root, "FILLED"),
    )
