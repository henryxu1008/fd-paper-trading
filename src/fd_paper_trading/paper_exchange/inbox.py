"""Private notifications. All producers serialize on the existing exchange wallet lock."""

from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import any_, column, func, or_, select, table, update
from sqlalchemy.dialects.postgresql import insert

from ..errors import APIError
from .account_context import AccountContext, WalletObserver
from .catalogue import PAIRS, Pair
from .market import first_crossing
from .ledger_facts import FILLS
from .models import Entry, Message, NotificationPreference, PriceAlert, Trade, Wallet
from .rules import number, threshold
from .tape import SYNTHETIC, Frame, session_open



def _emit(exchange: AccountContext, kind: str, category: str, ts: int, **detail) -> None:
    exchange.session.add(Message(user_id=exchange.user_id, kind=kind, category=category,
                                 occurred_at=ts, detail=detail))


def liquidation_waiting(exchange: AccountContext, trade: Trade, ts: int) -> None:
    """The exit is locked, but no fill exists to announce the risk yet."""
    _emit(exchange, "LIQUIDATION_WAITING", "risk", ts, trade_id=str(trade.id),
          symbol=trade.symbol, product=trade.product, side=trade.side,
          reason="LIQUIDATED", remaining=number(trade.quantity))


def on_entry(exchange: AccountContext, entry: Entry, trade: Trade | None) -> None:
    """Capture immutable fill facts in the same transaction, never on an HTTP retry."""
    if entry.kind not in FILLS:
        return
    facts = entry.detail
    kind = entry.kind
    if kind == "PARTIAL_CLOSE" and facts.get("reason") == "LIQUIDATED":
        kind = "LIQUIDATION_PARTIAL"
    category = "risk" if kind in ("LIQUIDATED", "LIQUIDATION_PARTIAL") else "option" if kind == "EXPIRED" else "trade"
    fields = {k: facts[k] for k in ("quantity", "price", "leader", "copy_id", "origin", "alias", "template")
              if k in facts}
    if trade:
        fields.update(symbol=trade.symbol, product=trade.product, side=trade.side, trade_id=str(trade.id))
        if trade.expires_at:
            fields["expires_at"] = trade.expires_at
        if entry.kind == "PREMIUM":
            fields["price"] = number(trade.entry_price)
    else:
        fields.update(symbol=facts["symbol"], product=facts["product"], side=facts["side"])
    if category == "risk":
        fields.update(reason="LIQUIDATED", remaining=facts.get("remaining", "0"))
    _emit(exchange, kind, category, entry.occurred_at, sequence=entry.sequence, **fields)


def warn(exchange: AccountContext, trade: Trade, now: int, frame: Frame, *, edge=None) -> None:
    """Warn once per live position. A settled position never gets a late warning."""
    plan = trade.plan or {}
    if trade.status != "ACTIVE" or plan.get("warned") or plan.get("exit"):
        return
    details = dict(symbol=trade.symbol, product=trade.product, side=trade.side,
                   trade_id=str(trade.id), quantity=number(trade.quantity))
    if trade.product == "options":
        lead = 15 if trade.expires_at - trade.created_at <= 60 else 60
        if not 0 < trade.expires_at - now <= lead:
            return
        _emit(exchange, "OPTION_DUE", "option", now, expires_at=trade.expires_at, **details)
    elif trade.product == "futures" and frame.tradable and session_open(exchange.tape, PAIRS[trade.symbol], now):
        edge = threshold(trade) if edge is None else edge
        if edge is None or abs(frame.mark - edge) * 100 > frame.mark * 2:
            return
        _emit(exchange, "LIQUIDATION_RISK", "risk", now, price=number(frame.mark),
              liquidation_price=number(edge), **details)
    else:
        return
    trade.plan = {**plan, "warned": True}


def _alert_row(alert: PriceAlert) -> dict:
    return {"id": str(alert.id), "symbol": alert.symbol, "direction": alert.direction,
            "target": number(alert.target.normalize()), "created_at": alert.created_at}


async def active(exchange: AccountContext) -> list[PriceAlert]:
    return list(await exchange.session.scalars(select(PriceAlert).where(
        PriceAlert.user_id == exchange.user_id
    ).order_by(PriceAlert.created_at.desc(), PriceAlert.id)))


async def alerts(exchange: AccountContext) -> list[dict]:
    return [_alert_row(row) for row in await active(exchange)]


async def create(exchange: WalletObserver, pair: Pair, direction: str, target: Decimal) -> dict:
    _, now = await exchange._lock()
    frame = exchange.frame(pair.symbol, now).require()
    if not session_open(exchange.tape, pair, now):
        raise APIError("market_closed", "Market is closed", 409)
    if (target <= 0 or target % pair.price_step or
            (target <= frame.mark if direction == "above" else target >= frame.mark)):
        raise APIError("invalid_alert", "Check target, tick size and direction")
    existing = await active(exchange)
    if any(a.symbol == pair.symbol and a.direction == direction and a.target == target for a in existing):
        raise APIError("duplicate_alert", "Alert already active", 409)
    if len(existing) >= 30:
        raise APIError("too_many_alerts", "At most 30 active alerts", 409)
    alert = PriceAlert(id=uuid4(), user_id=exchange.user_id, symbol=pair.symbol, direction=direction,
                       target=target, created_at=now, checked_at=frame.at)
    exchange.session.add(alert)
    await exchange.session.commit()
    return _alert_row(alert)


async def cancel(exchange: WalletObserver, alert_id: UUID) -> None:
    await exchange._lock()
    row = await exchange.session.scalar(select(PriceAlert).where(
        PriceAlert.user_id == exchange.user_id, PriceAlert.id == alert_id))
    if not row:
        raise APIError("alert_missing", "No such active alert", 404)
    await exchange.session.delete(row)
    await exchange.session.commit()


async def advance(exchange: AccountContext, now: int) -> None:
    """Check the first crossing, even if quotes reversed while the worker was down."""
    rows = await active(exchange)
    samples = {}
    for alert in rows:
        symbol = alert.symbol
        below = alert.direction == "below"
        if exchange.tape is SYNTHETIC:
            hit = first_crossing(PAIRS[symbol], alert.checked_at, now, alert.target, below=below)
            frame = exchange.tape.frame(symbol, hit) if hit else None
            until = now
        else:
            until = exchange.frame(symbol, now).at
            if until <= alert.checked_at:
                continue
            if symbol not in samples:
                start = min(a.checked_at for a in rows if a.symbol == symbol)
                samples[symbol] = await exchange.tape.replay(exchange.session, symbol, start, until)
            frame = next((f for f in samples[symbol] if f.at > alert.checked_at and
                          (f.mark <= alert.target if below else f.mark >= alert.target)), None)
        if frame:
            _emit(exchange, "PRICE_BELOW" if below else "PRICE_ABOVE", "price", frame.at,
                  symbol=symbol, product="spot", target=number(alert.target.normalize()),
                  price=number(frame.mark), alert_id=str(alert.id))
            await exchange.session.delete(alert)
        elif until - alert.checked_at >= 60 or exchange.tape is not SYNTHETIC:
            alert.checked_at = until


def preferences(row: NotificationPreference | None) -> dict:
    if row is None:
        return dict(revision=0, categories=["trade", "price", "risk", "option"], quiet_start=None, quiet_end=None)
    return dict(revision=row.revision, categories=row.categories, quiet_start=row.quiet_start, quiet_end=row.quiet_end)


async def save_preferences(exchange: AccountContext, *, owner: UUID, revision: int, categories: list[str],
                           quiet_start: int | None, quiet_end: int | None) -> dict:
    if owner != exchange.user_id:
        raise APIError("account_changed", "Reload the active account", 409)
    if (len(categories) != len(set(categories)) or (quiet_start is None) != (quiet_end is None)
            or quiet_start is not None and quiet_start == quiet_end):
        raise APIError("invalid_preferences", "Use unique categories and a valid UTC time range")
    # Both the first write and all subsequent updates compare a version in SQL.
    # Editing preferences must never create a wallet or acquire its trading lock.
    values = dict(revision=revision + 1, categories=categories, quiet_start=quiet_start, quiet_end=quiet_end)
    table = NotificationPreference
    if revision == 0:
        stmt = insert(table).values(user_id=owner, **values).on_conflict_do_nothing()
    else:
        stmt = update(table).where(table.user_id == owner, table.revision == revision).values(**values)
    if (await exchange.session.scalar(stmt.returning(table.revision))) is None:
        raise APIError("preferences_changed", "Reload the latest notification preferences", 409)
    await exchange.session.commit()
    return values


def _outside_quiet(minutes):
    # Minutes since midnight UTC on the venue clock, including overnight intervals.
    start, end = NotificationPreference.quiet_start, NotificationPreference.quiet_end
    return or_(start.is_(None), (minutes - start + 1440) % 1440 >= (end - start + 1440) % 1440)


# The Alembic-owned projection is rebuilt from messages on upgrade. Cache
# identities are owner-local and change in the same commit as the source rows.
_state = table("exchange_inbox_state", column("user_id"), column("unread"), column("generation"))


def _alert_count(user):
    return select(func.count()).select_from(PriceAlert).where(PriceAlert.user_id == user).scalar_subquery()


def summary_key(exchange: AccountContext):
    """Piggyback invalidation on the existing locked portfolio probe."""
    user = exchange.user_id
    pref = NotificationPreference
    # A preference can change independently of the wallet. Key the quiet
    # boundary on the same UTC minute used by the summary, even with no writes.
    return (
        select(_state.c.generation).where(_state.c.user_id == user).scalar_subquery().label("generation"),
        select(pref.revision).where(pref.user_id == user).scalar_subquery().label("preference"),
        select(_outside_quiet(exchange.clock() // 60 % 1440)).where(
            pref.user_id == user).scalar_subquery().label("audible"),
        _alert_count(user).label("alerts"),
    )


async def summary(exchange: AccountContext) -> dict:
    user = exchange.user_id
    pref = NotificationPreference
    # Select the newest eligible unread event across the entire batch. A later
    # muted fill must not hide a risk warning in the same stream update.
    allowed = (or_(pref.user_id.is_(None), Message.category == any_(pref.categories))
               & _outside_quiet((Message.occurred_at // 60) % 1440)
               & _outside_quiet(exchange.clock() // 60 % 1440))
    total = select(_state.c.unread).where(_state.c.user_id == user).scalar_subquery()
    candidate = select(Message.id).outerjoin(pref, pref.user_id == user).where(
        Message.user_id == user, Message.read_at.is_(None), allowed
    ).order_by(Message.id.desc()).limit(1).correlate(None).scalar_subquery()
    unread = select(func.coalesce(total, 0).label("total"), candidate.label("arrival_id")).cte()
    count = _alert_count(user)
    last = select(Message.id, Message.kind, Message.detail["symbol"].astext.label("symbol"),
                  Message.detail["origin"].astext.label("origin")).where(
        Message.user_id == user).order_by(Message.id.desc()).limit(1).cte()
    row = (await exchange.session.execute(select(
        unread.c.total.label("unread"), count.label("alerts"),
        func.coalesce(select(last.c.id).scalar_subquery(), 0).label("latest_id"),
        select(last.c.kind).scalar_subquery().label("kind"), select(last.c.symbol).scalar_subquery().label("symbol"),
        select(last.c.origin).scalar_subquery().label("origin"),
        pref, unread.c.arrival_id, Message.kind.label("arrival_kind"),
        Message.detail["symbol"].astext.label("arrival_symbol"), Message.detail["origin"].astext.label("arrival_origin"),
    ).select_from(unread).outerjoin(pref, pref.user_id == user)
        .outerjoin(Message, Message.id == unread.c.arrival_id))).mappings().one()
    result = dict(row)
    result["preferences"] = preferences(result.pop("NotificationPreference"))
    result["arrival"] = {k: result.pop("arrival_" + k) for k in ("id", "kind", "symbol", "origin")}
    if result["arrival"]["id"] is None:
        result["arrival"] = None
    if result.get("origin") is None:
        result.pop("origin", None)
    return result


async def messages(exchange: AccountContext, category: str, unread: bool, before: int | None) -> dict:
    # All producers and mark_read take the wallet's write lock. Share it for
    # this short read so the badge and the page reflect the same read state.
    # A GET must not initialize a new wallet or grant practice funds.
    await exchange.session.scalar(select(Wallet.user_id).where(
        Wallet.user_id == exchange.user_id).with_for_update(read=True))
    info = await summary(exchange)
    query = select(Message).where(Message.user_id == exchange.user_id, Message.id <= info["latest_id"])
    if before is not None:
        query = query.where(Message.id < before)
    if unread:
        query = query.where(Message.read_at.is_(None))
    if category != "all":
        query = query.where(Message.category == category)
    rows = list(await exchange.session.scalars(query.order_by(Message.id.desc()).limit(31)))
    items = [{"id": r.id, "time": r.occurred_at, "kind": r.kind, "category": r.category,
              "read": r.read_at is not None, **r.detail} for r in rows[:30]]
    return {**info, "items": items, "before": items[-1]["id"] if len(rows) > 30 else None}


async def mark_read(exchange: WalletObserver, item: int | None, through: int | None) -> dict:
    if (item is None) == (through is None):
        raise APIError("invalid_message", "Choose one message or a read-through cursor")
    await exchange._lock()
    # Reject unknown and foreign cursors. A click can never clear a later arrival.
    if await exchange.session.scalar(select(Message.id).where(
        Message.user_id == exchange.user_id, Message.id == (item or through)
    )) is None:
        raise APIError("not_found", "Unknown message", 404)
    await exchange.session.execute(update(Message).where(
        Message.user_id == exchange.user_id, Message.read_at.is_(None),
        Message.id == item if item is not None else Message.id <= through,
    ).values(read_at=exchange.clock()))
    result = await summary(exchange)
    await exchange.session.commit()
    return result
