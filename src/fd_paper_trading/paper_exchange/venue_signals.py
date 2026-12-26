"""One source, ledger entry and grant for both reservation and final dispatch."""
from decimal import ROUND_DOWN

from sqlalchemy import select
from sqlalchemy.orm import lazyload

from . import access, strategies
from .models import CopyPlan, Entry, Wallet
from .strategy_decisions import approved_definition, release
from .venue_adapter import DEFAULT_SPOT
from .venue_client_transport import VenueError, require
from .venue_control import Plan
from .venue_inventory import inventory
from .venue_terms import amount

MAX_SIGNAL_AGE = 60


def kind(source):
    return {"trader": "copy", "strategy": "strategy", "bot": "bot", "copy": "copy"}[strategies.origin(source)]


async def source_for_grant(db, owner, sid, *, selling=False):
    row = await db.scalar(select(CopyPlan).options(lazyload("*")).where(
        CopyPlan.user_id == owner, CopyPlan.id == sid,
    ).execution_options(populate_existing=True))
    require(row and row.symbol in DEFAULT_SPOT, "disabled")
    # New grants always require RUNNING. An existing grant may follow
    # the remaining legs of a signal exit, never a stop or a protective sale.
    require(row.status == "RUNNING" or (
        selling and row.status == "SELLING" and row.reason == "SIGNAL" and kind(row) in ("copy", "strategy")
    ), "disabled")
    return row


def check_age(entry):
    now = access.now()
    sample = entry.detail.get("sample")
    require(type(sample) is int and 0 <= now - sample <= MAX_SIGNAL_AGE
            and 0 <= now - entry.occurred_at <= MAX_SIGNAL_AGE, "stale")


def fields(entry, plan, snapshot):
    spec = _spot(snapshot, plan.symbol)
    data = entry.detail
    require(data.get("source") == "public" and data.get("symbol") == plan.symbol, "stale")
    check_age(entry)
    buy = entry.kind == "COPY_BUY"
    # Round size down, and price toward the safer side of the requested limit.
    tick, step = amount(spec["tick"]), amount(spec["step"])
    price = amount(data["price"])
    units = (price / tick).to_integral_value(rounding=ROUND_DOWN)
    if not buy and units * tick < price:
        units += 1
    size = (amount(data["quantity"]) // step) * step
    require(size > 0, "limit")
    return dict(product="spot", symbol=plan.symbol, price=format(units * tick, "f"),
                quantity=format(size, "f"), side="BUY" if buy else "SELL", reduce_only=False,
                leverage="1", margin_mode="cash", position_mode="net")


async def _next(db, plan):
    return await db.scalar(select(Entry).where(
        Entry.user_id == plan.owner, Entry.sequence > plan.cursor,
        Entry.kind.in_(("COPY_BUY", "COPY_SELL")), Entry.detail["copy_id"].astext == str(plan.source_id),
    ).order_by(Entry.sequence).limit(1))


async def granted_entry(db, plan):
    # Waiting for depth can leave a signal exit without a new ledger entry.
    entry = await _next(db, plan)
    await _check_source(db, plan, entry)
    return entry


async def _check_source(db, plan, entry):
    selling = entry is None or (entry.kind == "COPY_SELL" and entry.detail.get("reason") == "SIGNAL")
    source = await source_for_grant(db, plan.owner, plan.source_id, selling=selling)
    require(plan.symbol == source.symbol and plan.kind == kind(source), "conflict")
    require(release(source) == plan.source_release, "conflict")
    if entry and plan.source_release:
        require(entry.detail.get("strategy_release") == str(plan.source_release)
                and await approved_definition(db, source), "conflict")


async def _active(db, a, ctl, pid):
    plan = await db.get(Plan, pid, populate_existing=True)
    require(plan and a.allow_auto and plan.owner == a.owner and plan.binding == a.binding
            and plan.epoch == ctl.epoch and plan.status == "active", "disabled")
    return plan


async def reserve_signal(db, a, ctl, pid, sequence, requested, snapshot):
    plan = await _active(db, a, ctl, pid)
    entry = await granted_entry(db, plan)
    require(entry and entry.sequence == sequence and fields(entry, plan, snapshot) == requested, "conflict")
    # The cursor commits atomically with the order reservation.
    plan.cursor = sequence
    return plan


async def dispatch_signal(db, a, ctl, order, snapshot):
    """The cursor has advanced. Re-read the exact reservation, never the next signal."""
    plan = await _active(db, a, ctl, order.plan_id)
    route = order.routing or {}
    sequence = route.get("signal_sequence")
    require(str(plan.grant_id) == route.get("grant_id") and type(sequence) is int and plan.cursor == sequence
            and (str(plan.source_release) if plan.source_release else None) == route.get("source_release"), "disabled")
    # Paper workers serialize on the wallet. Hold it only until dispatch
    # admission commits, in the same owner -> wallet order as authorization.
    await db.scalar(select(Wallet.sequence).where(Wallet.user_id == a.owner).with_for_update())
    entry = await db.get(Entry, (a.owner, sequence), populate_existing=True)
    require(entry and entry.kind in ("COPY_BUY", "COPY_SELL")
            and entry.detail.get("copy_id") == str(plan.source_id), "conflict")
    await _check_source(db, plan, entry)
    require(fields(entry, plan, snapshot) == order.fields, "conflict")
    if order.fields["side"] == "SELL":
        # Include all other outstanding sales and base-asset fees in the new snapshot.
        await inventory(db, a, snapshot, plan.symbol, selling=plan.id,
                        quantity=amount(order.fields["quantity"]), exclude=order.request_id)
    return entry


def _spot(snapshot, symbol):
    for spec in snapshot["instruments"]:
        if spec["product"] == "spot" and spec["symbol"] == symbol:
            return spec
    raise VenueError("unsupported")
