"""Explicit consent for future paper fills, separate from strategy publication.

Only the elected writer ever reads the publisher cursor for automation. A
subscription never takes its publisher's wallet lock. Withdrawal serializes on
the grant row, and a later opt-in always has a new public identifier.
"""
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import case, func, select, tuple_, update

from ..errors import APIError
from ..persistence.models import User
from .catalogue import PAIRS
from .models import Entry, FillChannel as Channel, Wallet
from .tape import source_for

SPOT = ("BUY", "SELL")
CONTRACTS = ("OPEN", "CLOSED", "PARTIAL_CLOSE", "TAKE_PROFIT", "STOP_LOSS", "TRAILING", "LIQUIDATED")
MAX_AGE = 30
MAX_POSITIONS = 8
MAX_BUDGET = 10000
BATCH = 64
RECENT_SCAN = 512


def channel_info(channel, owner):
    return {
        "id": channel.id, "alias": "Paper-" + channel.id[:10], "mine": channel.user_id == owner,
        "symbol": channel.symbol, "product": channel.product, "started_at": channel.started_at,
        "active": channel.ended_at is None,
    }


def visible():
    return select(Channel).join(User, User.id == Channel.user_id).where(
        Channel.ended_at.is_(None), User.is_active,
    )


async def listing(db, viewer, before=None, symbol=None):
    query = visible()
    if symbol:
        query = query.where(Channel.symbol == symbol)
    if before:
        query = query.where(tuple_(Channel.started_at, Channel.id) < tuple_(*before))
    rows = (await db.scalars(query.order_by(Channel.started_at.desc(), Channel.id.desc()).limit(21))).all()
    mine = await db.scalar(visible().where(Channel.user_id == viewer))
    return {
        "items": [channel_info(row, viewer) for row in rows[:20]],
        "mine": channel_info(mine, viewer) if mine else None,
        "next": [rows[19].started_at, rows[19].id] if len(rows) > 20 else None,
        "limits": {"max_age": MAX_AGE, "positions": MAX_POSITIONS, "budget": MAX_BUDGET},
    }


async def share(exchange, request_id, product, symbol):
    if symbol not in PAIRS or source_for(exchange.tape, symbol) == "unavailable":
        raise APIError("invalid_symbol", "Unknown paper market")
    db = exchange.session
    wallet, now, _ = await exchange.synchronize()
    previous = await db.scalar(select(Channel).where(
        Channel.user_id == wallet.user_id, Channel.request_id == request_id,
    ))
    if previous:
        if previous.product != product or previous.symbol != symbol:
            raise APIError("request_conflict", "Use a different sharing request", 409)
        return channel_info(previous, wallet.user_id)
    if await db.scalar(visible().where(Channel.user_id == wallet.user_id)):
        raise APIError("copy_state", "Withdraw the existing channel first", 409)
    channel = Channel(id=uuid4().hex, user_id=wallet.user_id, request_id=request_id, product=product,
                      symbol=symbol, started_at=now, after_sequence=wallet.sequence)
    db.add(channel)
    result = channel_info(channel, wallet.user_id)
    await db.commit()
    return result


async def revoke(db, owner, channel_id=None):
    query = update(Channel).where(Channel.user_id == owner, Channel.ended_at.is_(None))
    if channel_id:
        query = query.where(Channel.id == channel_id)
    result = await db.execute(query.values(ended_at=func.floor(func.extract("epoch", func.now()))))
    if channel_id and not result.rowcount:
        # Repeat withdrawal is safe, but never confirm another user's channel.
        if not await db.scalar(select(Channel.id).where(Channel.id == channel_id, Channel.user_id == owner)):
            raise APIError("trader_unavailable", "Channel unavailable", 404)


async def source(db, channel_id):
    # Lock just the grant through the subscriber transaction. Source writes
    # continue without blocking. Its committed journal is read by primary key.
    query = visible().add_columns(Wallet.sequence).join_from(Channel, Wallet, Wallet.user_id == Channel.user_id)
    row = (await db.execute(query.where(Channel.id == channel_id).with_for_update(read=True, of=Channel))).one_or_none()
    return (row[0], row[1]) if row else (None, None)


def scoped(channel):
    kinds = SPOT if channel.product == "spot" else CONTRACTS
    return (Entry.trade_id.is_not(None) & Entry.kind.in_(kinds) & (Entry.occurred_at >= channel.started_at)
            & (Entry.detail["symbol"].astext == channel.symbol)
            & (Entry.detail["product"].astext == channel.product))


async def recent(db, viewer, channel_id):
    channel, through = await source(db, channel_id)
    if not channel:
        raise APIError("trader_unavailable", "Channel withdrawn", 404)
    # No raw journal, quantity, leverage, position identifiers or owner keys.
    rows = await db.execute(select(
        Entry.kind, Entry.occurred_at, Entry.detail["side"].astext.label("side"),
        Entry.detail["price"].astext.label("price"),
    ).where(Entry.user_id == channel.user_id, Entry.sequence > max(channel.after_sequence, through - RECENT_SCAN),
            Entry.sequence <= through, scoped(channel)).order_by(Entry.sequence.desc()).limit(12))
    return {**channel_info(channel, viewer), "signals": [dict(r._mapping) for r in rows]}


async def subscribe(exchange, intent):
    db = exchange.session
    channel, cursor = await source(db, intent["id"])
    if not channel or channel.user_id == exchange.user_id:
        raise APIError("trader_unavailable", "Choose another active publisher", 409)
    if (Decimal(intent["budget"]) > MAX_BUDGET or not 1 <= Decimal(intent["stop_pct"]) <= 50
            or not Decimal("0.1") <= Decimal(intent["slippage_pct"]) <= 3
            or intent["leverage"] not in (1, 2, 3, 5)
            or (channel.product == "spot" and intent["leverage"] != 1)):
        raise APIError("invalid_copy", "Check practice copy limits")
    spec = dict(origin="copy", mode="fills", alias=channel_info(channel, exchange.user_id)["alias"],
                product=channel.product, cursor=cursor, leverage=intent["leverage"],
                slippage_pct=intent["slippage_pct"], contracts={}, links={})
    return channel.id, spec, channel.symbol, Decimal(0)


async def read_batch(db, channel, after, through):
    """Bound the scan, including unrelated entries. Never pass a gap.

    The sequence is assigned under the producer wallet lock and commits with
    its fill. Timestamps can repeat or regress. Only the sequence orders events.
    """
    eligible = scoped(channel)
    facts = (Entry.kind, Entry.occurred_at, Entry.trade_id, Entry.detail["side"].astext,
             Entry.detail["price"].astext, Entry.detail["quantity"].astext)
    columns = [case((eligible, col)).label(name) for name, col in zip(
        ("kind", "at", "key", "side", "price", "size"), facts, strict=True)]
    return (await db.execute(select(Entry.sequence, *columns).where(
        Entry.user_id == channel.user_id, Entry.sequence > max(after, channel.after_sequence), Entry.sequence <= through
    ).order_by(Entry.sequence).limit(BATCH))).all()
