"""Owner-scoped snapshots and overlapping, idempotent venue history imports."""

import asyncio
from decimal import Decimal, localcontext
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import BigInteger, ForeignKey, Index, String, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import access, order_history, venue_book, venue_statement
from .venue_adapter import Symbol
from .venue_client import VenueError
from .venue_cash import Movement
from .venue_native import LIST_ID_PATTERN, Feature
from .venue_config import Account, accounts

__all__ = ["Account", "accounts", "latest", "overview", "sync"]


class VenueSnapshot(ExchangeBase):
    __tablename__ = "exchange_venue_snapshots"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    read_key: Mapped[str | None] = mapped_column(String(64))
    synced_at: Mapped[int | None] = mapped_column(BigInteger)
    cursor: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(BigInteger)
    busy_until: Mapped[int | None] = mapped_column(BigInteger)
    data: Mapped[dict] = mapped_column(JSONB)


class VenueEvent(ExchangeBase):
    __tablename__ = "exchange_venue_events"
    __table_args__ = (Index("ix_venue_history_time", "user_id", "binding", "at"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(112), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[dict] = mapped_column(JSONB)
    opening_fill: Mapped[dict | None] = mapped_column(JSONB)


async def anchor_partial_orders(db, account, opening):
    """Freeze only signed, strictly pre-opening observations of existing orders.

    This amount is evidence about earlier executions, never a synthetic fill,
    commission, tradable inventory or cash movement.
    """
    rows = await db.scalars(select(VenueEvent).where(
        VenueEvent.user_id == account.owner, VenueEvent.binding == account.binding,
        VenueEvent.data["kind"].astext == "order", VenueEvent.data["status"].astext == "partial",
        VenueEvent.at < opening, VenueEvent.opening_fill["filled"].astext.is_(None),
    ))
    for row in rows:
        data = row.data
        if (data.get("side") and data.get("filled") and data.get("quantity")
                and 0 < Decimal(data["filled"]) < Decimal(data["quantity"])):
            row.opening_fill = dict(at=row.at, side=data["side"], filled=data["filled"])
    await db.flush()


# Only explicitly modeled fields can cross into the database and the browser.
Amount = Annotated[str, Field(pattern=r"^[0-9]{1,24}(?:\.[0-9]{1,24})?$")]
Asset = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")]
Product = Literal["spot", "swap"]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Balance(Record):
    asset: Asset
    free: Amount
    locked: Amount
    total: Amount
    price: Amount | None
    cash: Amount | None = None


class Position(Record):
    symbol: Symbol
    side: Literal["LONG", "SHORT"]
    quantity: Amount
    mark_price: Amount | None
    notional: Amount | None
    leverage: Amount | None
    margin_mode: Literal["isolated", "cross"]
    liquidation_price: Amount | None
    margin_ratio: Amount | None


class Instrument(Record):
    symbol: Symbol
    product: Product
    tick: Amount
    step: Amount
    minimum: Amount
    min_notional: Amount = "0"
    native: list[Feature] = Field(default_factory=list, exclude_if=lambda v: not v)
    contract_size: Amount
    mark_price: Amount | None
    leverage: Amount
    margin_mode: Literal["cash", "isolated", "cross"]
    position_mode: Literal["net", "hedge"]


Signed = Annotated[str, Field(pattern=r"^-?[0-9]{1,24}(?:\.[0-9]{1,24})?$")]


class Event(Record):
    # A remote client ID is a hint for matching an outstanding intent. Never
    # store an arbitrary client-supplied string in the event feed.
    client_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$", exclude=True)
    id: str = Field(pattern=r"^[A-Za-z0-9.:_-]{1,64}$")
    order_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,31}$", exclude_if=lambda value: value is None)
    filled: Amount | None = Field(default=None, exclude_if=lambda value: value is None)
    native_type: Literal["TAKE_PROFIT_LIMIT", "STOP_LOSS_LIMIT"] | None = Field(default=None, exclude_if=lambda v: v is None)
    trigger: Amount | None = Field(default=None, exclude_if=lambda v: v is None)
    list_id: str | None = Field(default=None, pattern=LIST_ID_PATTERN, exclude_if=lambda v: v is None)
    kind: Literal["order", "fill", "funding", "liquidation"]
    symbol: Symbol
    product: Product
    side: Literal["BUY", "SELL"] | None
    quantity: Amount | None
    price: Amount | None
    fee: Signed | None
    quote: Amount | None = Field(default=None, exclude_if=lambda v: v is None)
    pnl: Signed | None = Field(default=None, exclude_if=lambda v: v is None)
    cash_change: Signed | None = Field(default=None, exclude_if=lambda v: v is None)
    fee_asset: Asset | None
    status: Literal["open", "partial", "filled", "canceled", "rejected", "unknown", "settled"]
    at: int = Field(ge=0, le=9999999999)
    millisecond: int | None = Field(default=None, ge=0, lt=1000, exclude_if=lambda v: v is None)


class Snapshot(Record):
    balances: list[Balance]
    positions: list[Position]
    instruments: list[Instrument]
    events: list[Event] = Field(max_length=20000)
    movements: list[Movement] = Field(default_factory=list, max_length=11000)
    complete: bool
    history_through: int | None = None
    observed_from: int | None = Field(default=None, ge=0, le=9999999999)
    observed_at: int | None = Field(default=None, ge=0, le=9999999999)
    cash_through: int | None = Field(default=None, ge=0, le=9999999999)


def _validate(raw: dict) -> tuple[dict, list[Event], int | None]:
    result = Snapshot.model_validate(raw)
    for keys in (
        [b.asset for b in result.balances],
        [(p.symbol, p.side, p.margin_mode) for p in result.positions],
        [(i.symbol, i.product, i.margin_mode) for i in result.instruments],
    ):
        if len(set(keys)) != len(keys):
            raise VenueError("conflict")
    for item in result.instruments:
        if (item.product == "spot") != (item.margin_mode == "cash") or any(
            not Decimal(v) for v in (item.tick, item.step, item.minimum, item.contract_size, item.leverage)
        ):
            raise VenueError("unavailable")
    if any((e.fee is None) != (e.fee_asset is None) for e in result.events):
        raise VenueError("unavailable")
    for event in result.events:
        if event.native_type or event.trigger or event.list_id:
            if (event.kind != "order" or event.product != "spot" or not event.native_type
                    or not event.trigger or Decimal(event.trigger) <= 0):
                raise VenueError("unavailable")
    transfers = {}
    for movement in result.movements:
        if transfers.setdefault((movement.kind, movement.id), movement) != movement:
            raise VenueError("conflict")
    data = result.model_dump(exclude={"events", "history_through"})
    return data, result.events, result.history_through


def _unresolved():
    return ((VenueEvent.data["kind"].astext == "order")
            & VenueEvent.data["status"].astext.in_(("open", "partial", "unknown")))


async def _history_symbols(db: AsyncSession, account: Account) -> tuple[str, ...]:
    # An imported order may never have been submitted by this app. Conversely
    # a local intent may still be absent from the exchange's history feed.
    from .execution import TERMINAL
    from .venue_control import VenueOrder

    imported = select(VenueEvent.data["symbol"].astext).where(
        VenueEvent.user_id == account.owner, VenueEvent.binding == account.binding,
        VenueEvent.data["product"].astext == "spot", _unresolved(),
    )
    local = select(VenueOrder.fields["symbol"].astext).where(
        VenueOrder.owner == account.owner, VenueOrder.binding == account.binding,
        VenueOrder.fields["product"].astext == "spot", VenueOrder.status.not_in(TERMINAL),
    )
    symbols = await db.scalars(imported.union(local))
    return tuple(sorted(set(symbols).difference(account.spot_symbols)))


async def _originals(db, account, incoming):
    """Associate a lost acknowledgement with its intent without changing execution state."""
    from .venue_control import VenueOrder

    keys = {e.client_id for _, e in incoming if e.kind == "order" and e.client_id}
    if not keys:
        return {}
    orders = await db.scalars(select(VenueOrder).where(
        VenueOrder.owner == account.owner, VenueOrder.binding == account.binding, VenueOrder.client_id.in_(keys),
    ))
    return {order.client_id: order for order in orders}


def _same_order(order, event):
    from .venue_native import trigger_type

    fields, route = order.fields, order.routing or {}
    if event.native_type:
        if "native" not in fields:
            return False
        stop = route.get("member") == "stop_loss"
        kind = "STOP_LOSS_LIMIT" if stop else trigger_type(fields)
        trigger = fields["native"]["stop_trigger" if stop else "trigger"]
        if event.native_type != kind or not event.trigger or Decimal(event.trigger) != Decimal(trigger):
            return False
        if bool(route.get("peer")) != bool(event.list_id) or route.get("group_id", event.list_id) != event.list_id:
            return False
    elif "native" in fields and (route.get("peer") or not order.venue_order_id):
        # In particular, an OKX algo client ID is not a spawned order ID.
        return False
    if pending := route.get("pending"):
        if event.quantity and event.price and all(Decimal(getattr(event, k)) == Decimal(pending[k]) for k in ("quantity", "price")):
            fields = pending | {k: fields[k] for k in ("symbol", "side", "product")}
    return ((not order.venue_order_id or order.venue_order_id == event.id)
            and (fields["product"], fields["symbol"], fields["side"]) == (event.product, event.symbol, event.side)
            and event.quantity and Decimal(event.quantity) == Decimal(fields["quantity"])
            and event.price and Decimal(event.price) == Decimal(fields["price"]))


async def _history(db: AsyncSession, account: Account, events: list[Event], *, caught_up=True, accepted=None) -> bool:
    """Overlap may repeat a fill or advance an order. Never rewrite a disputed payment."""
    incoming = [(f"{e.kind}:{e.product}:{e.symbol}:{e.id}", e) for e in events]
    keys = {key for key, _ in incoming}
    needed = VenueEvent.event_key.in_(keys)
    if caught_up:
        # A previously open order may predate every history page, especially
        # after outages. Its absence cannot prove a fill or cancellation.
        needed = or_(needed, _unresolved())
    rows = await db.scalars(select(VenueEvent).where(
        VenueEvent.user_id == account.owner, VenueEvent.binding == account.binding,
        needed,
    ))
    saved = {row.event_key: row for row in rows}
    existing = len(saved)
    matched = True
    for key in saved.keys() - keys:
        row = saved[key]
        before = order_history.imported_state(row.data)
        row.data = {**row.data, "status": "unknown"}
        order_history.imported_change(db, account, row, before, missing=True)
        matched = False
    originals = await _originals(db, account, incoming)
    for key, event in incoming:
        data = event.model_dump()
        row = saved.get(key)
        before = order_history.imported_state(row.data) if row else None
        if event.kind == "order":
            if row and row.opening_fill and row.opening_fill["side"] != event.side:
                matched = False
                continue
            # Older imports did not store native activation terms. Once
            # supplied, these terms must remain bound to the same order even
            # if a cancellation changes the exchange's client identifier.
            if row and row.data.get("native_type"):
                if (event.native_type != row.data["native_type"] or event.list_id != row.data.get("list_id")
                        or not event.trigger or Decimal(event.trigger) != Decimal(row.data["trigger"])):
                    matched = False
                    continue
                data["trigger"] = row.data["trigger"]
            if row and row.data.get("request_id"):
                data["request_id"] = row.data["request_id"]
            if original := originals.get(event.client_id):
                if not _same_order(original, event) or data.get("request_id", str(original.request_id)) != str(original.request_id):
                    matched = False
                    continue
                data["request_id"] = str(original.request_id)
        if row is None:
            row = VenueEvent(user_id=account.owner, binding=account.binding, event_key=key, at=event.at, data=data)
            db.add(row)
            saved[key] = row
            if accepted is not None:
                accepted.append((key, data))
        elif (event.kind != "order" and data != row.data
              and data.keys() - row.data.keys() <= {"order_id", "quote", "pnl", "cash_change", "millisecond"}
              and all(data.get(k) == v for k, v in row.data.items())):
            # Enrich only fields absent from legacy receipts.
            row.data = data
            if accepted is not None:
                accepted.append((key, data))
        elif data != row.data:
            if event.kind != "order":
                matched = False
            elif event.at >= row.at:
                previous_status, previous_filled = before
                _, filled = order_history.imported_state(data)
                # Stored timestamps are in seconds. A late open may have the
                # same timestamp as a partial or terminal fill. Never regress it.
                if previous_filled is not None and (filled is None or filled < previous_filled):
                    matched = False
                elif previous_status == "partial" and event.status == "open":
                    matched = False
                elif previous_status in ("open", "partial", "unknown"):
                    row.data, row.at = data, event.at
                elif (all(data.get(k) == v for k, v in row.data.items() if k not in ("filled", "at"))
                      and (previous_filled is None or previous_filled == filled)
                      and data.keys() - row.data.keys() <= {
                          "filled", "request_id", "native_type", "trigger", "list_id",
                      }):
                    # Keep terminal evidence stable. Enrich only absent
                    # fields, including native terms omitted before V5.1.
                    row.data = {**data, **row.data}
                else:
                    matched = False
        order_history.imported_change(db, account, row, before)
    if len(saved) - existing >= 1000:
        # On a first bulk import, autoanalyze may be a minute away. Keep
        # owner selectivity current before the first order-center read.
        # Skip contended tables and avoid sampling raw event JSON.
        await db.flush()
        await db.execute(text("""
            ANALYZE (SKIP_LOCKED)
              exchange_venue_events (user_id, binding, event_key, at),
              exchange_venue_order_changes (owner, origin, reference, id)
        """))
    return matched


async def _observed(db, account, expected):
    if not expected:
        return True
    await db.flush()
    events = await db.scalars(select(VenueEvent).where(
        VenueEvent.user_id == account.owner, VenueEvent.binding == account.binding,
        VenueEvent.event_key.in_([p.key for p in expected]),
    ))
    history = {e.event_key: e.data for e in events}
    return all((row := history.get(obs.key)) and obs.verified(row["status"], row.get("filled"))
               for obs in expected)


async def sync(db: AsyncSession, account: Account, *, expected=()) -> None:
    """Reserve a revision under the user lock, then release DB locks during I/O."""
    owner = await access.locked_user(db, account.owner)
    if not owner or not owner.is_active:
        raise VenueError("auth")
    row = await db.get(VenueSnapshot, (account.owner, account.binding), with_for_update=True, populate_existing=True)
    started = access.now()
    if row is None:
        row = VenueSnapshot(user_id=account.owner, binding=account.binding, revision=0, data={})
        db.add(row)
    elif (row.busy_until or 0) > started:
        raise VenueError("busy")
    row.revision += 1
    revision = row.revision
    row.busy_until = started + 120
    since = max((row.cursor or 0) - 60, 0)
    history_symbols = await _history_symbols(db, account)
    # A newly monitored pair needs its own first-day overlap. Never advance
    # an older cursor or discard a backlog when changing credentials.
    if row.read_key and row.read_key != account.key_id():
        since = min(since, started - 86400)
    await db.commit()

    error = None
    identity_mismatch = False
    try:
        async with asyncio.timeout(100):
            client = account.client()
            if await client.identity(write=False) != account.uid:
                identity_mismatch = True
                raise VenueError("conflict")
            raw = await client.read(since, history_symbols=history_symbols)
            received = access.now()
            data, events, through = _validate(raw)
            # Older adapters provide only a completed read. Never confuse
            # the cursor's start time with when the balance was observed.
            observed = data.pop("observed_at")
            observed = received if observed is None else observed
            requested = data.pop("observed_from")
            requested = observed if requested is None else requested
            cash_through = data.pop("cash_through")
            cash_through = observed if cash_through is None else cash_through
            if not started <= requested <= cash_through <= observed <= received:
                raise VenueError("unavailable")
            if through is not None and (data["complete"] or not since + 60 < through <= observed):
                raise VenueError("unavailable")
    except VenueError as exc:
        error = exc.code
    except Exception:
        # Network and validation errors can include private headers or response bodies.
        error = "unavailable"

    # Rejoin the owner lock used by the account page and order admission.
    # The caller may have been disabled, or the key rotated, while we waited.
    owner = await access.locked_user(db, account.owner)
    await db.refresh(row, with_for_update=True)
    if row.revision != revision:
        raise VenueError("conflict")
    row.busy_until = None
    if not owner or not owner.is_active:
        error = "auth"
    elif not error:
        try:
            if account not in accounts(account.owner):
                error = "configuration"
        except VenueError:
            error = "configuration"
    if error:
        from .venue_control import DENIED, invalidate_access

        if identity_mismatch or error in DENIED:
            await invalidate_access(db, account)
        # Keep the last known observations visible, but revoke trading eligibility.
        failures = ["sync_failed"]
        if "restore_required" in row.data.get("changes", ()) or row.data.get("restoring"):
            failures.append("restore_required")
        row.data = {**row.data, "matched": False, "complete": False, "changes": failures}
        row.data.pop("catching_up", None)
        from .venue_risk import observe
        await observe(db, account, outcome="fault")
        await db.commit()
        raise VenueError(error)

    changes, accepted = [], []
    movements = data.pop("movements")
    if row.synced_at and "ledger" not in row.data and "balances" in row.data:
        # A first upgrade sync can replace a partial order with a terminal
        # report. Capture the earlier observation before that replacement.
        await anchor_partial_orders(db, account, row.synced_at)
    if not await _history(db, account, events, caught_up=through is None, accepted=accepted):
        changes.append("event_conflict")
        data["complete"] = False
    elif through is None and not await _observed(db, account, expected):
        # A push can arrive before the order enters REST history. Keep the
        # original cursor so the next pull cannot skip the late receipt.
        changes.append("event_conflict")
        data["complete"] = False
    await venue_statement.reconcile(db, account, row, data, accepted, movements, observed, changes,
                                    observed_from=requested, cash_through=cash_through)
    progress = through is not None and set(changes) <= {"incomplete", "restore_required"}
    if progress:
        # An explicitly complete prefix of a longer catch-up advances only
        # that interval. The trading gate stays closed until caught up.
        row.cursor = through
        data["catching_up"] = True
    elif not changes:
        # Base the next overlap on request start, not response completion.
        row.cursor = started
    # Keep a non-secret label for a later restore even when this alias is
    # removed. Replacing a write configuration with a reader cannot erase it.
    previous = row.data.get("restore_profile", {})
    data["restore_profile"] = dict(alias=account.id, venue=account.venue, site=account.site.value,
                                   trading=account.trade_requested or bool(previous.get("trading")))
    row.data = {**data, "matched": not changes, "changes": changes}
    row.synced_at = started
    row.read_key = account.key_id()
    from .venue_risk import observe
    await observe(db, account, outcome="progress" if progress else "fault" if changes else "current")
    await db.commit()


async def invalidate_fill(db, account):
    """An execution acknowledgement invalidates the pre-fill balance immediately."""
    row = await db.get(VenueSnapshot, (account.owner, account.binding), with_for_update=True, populate_existing=True)
    if row and row.data.get("matched"):
        row.data = dict(row.data, matched=False, changes=["resync_fill"])


async def latest(db: AsyncSession, account: Account) -> dict | None:
    row = await db.get(VenueSnapshot, (account.owner, account.binding), populate_existing=True)
    return snapshot_view(account, row)


def snapshot_view(account, row) -> dict | None:
    if row is None:
        return None
    snapshot = dict(synced_at=row.synced_at, **row.data)
    snapshot.pop("restore_profile", None)
    snapshot.pop("restore_clean", None)
    if row.busy_until:
        snapshot.pop("catching_up", None)
        snapshot.update(matched=False, complete=False, changes=["syncing" if row.busy_until > access.now() else "sync_failed"])
    elif row.read_key and row.read_key != account.key_id():
        snapshot.pop("catching_up", None)
        snapshot.update(matched=False, complete=False, changes=["configuration_changed"])
    if snapshot.get("matched") and not snapshot.get("ledger"):
        snapshot.update(matched=False, changes=["statement_required"])
    return snapshot


async def overview(db: AsyncSession, uid: UUID, configured: list[Account] | None = None) -> dict:
    rows = []
    total = Decimal(0)
    if configured is None:
        configured = accounts(uid)
    for account in configured:
        if account.owner != uid:
            raise VenueError("permissions")
        summary = dict(
            id=account.id, venue=account.venue, adapter=account.adapter.describe(), credential=account.key_status(),
            can_write=account.can_write, max_order=format(account.max_order, "f"),
            max_daily=format(account.max_daily, "f"), max_leverage=account.max_leverage, allow_swap=account.allow_swap,
            allow_auto=account.allow_auto, synced_at=None, complete=False, matched=False,
            balances=[], positions=[], instruments=[], events=[], changes=[],
        )
        summary.update(await latest(db, account) or {})
        events = await db.scalars(select(VenueEvent.data).where(
            VenueEvent.user_id == uid, VenueEvent.binding == account.binding,
        ).order_by(VenueEvent.at.desc(), VenueEvent.event_key.desc()).limit(50))
        subtotal, unpriced = venue_book.valuation(summary["balances"])
        with localcontext() as ctx:
            ctx.prec = 110
            total += subtotal
        summary.update(events=list(events), total_usdt=format(subtotal, "f"), unpriced=unpriced)
        rows.append(summary)
    return {"accounts": rows, "total_usdt": format(total, "f")}
