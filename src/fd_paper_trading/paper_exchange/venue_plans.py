"""Explicit signal grants for public-quote sources. Grants are scoped to the current activation."""
import asyncio
from decimal import ROUND_DOWN
from uuid import uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.orm import lazyload

from . import access, recovery_gate, strategies, venue_accounts, venue_linked, venue_risk
from .models import CopyPlan, Entry, Wallet
from .strategy_decisions import approved_definition, release
from .venue_adapter import DEFAULT_SPOT
from .venue_client import VenueError
from .venue_config import configured_accounts
from .venue_inventory import inventory
from .venue_control import Control, Plan, VenueOrder, armed, audit, ready, scoped
from .venue_orders import amount, drain, manage, require, submit


def kind(source):
    return {"trader": "copy", "strategy": "strategy", "bot": "bot", "copy": "copy"}[strategies.origin(source)]


async def sources(db, owner):
    rows = await db.scalars(select(CopyPlan).where(
        CopyPlan.user_id == owner, CopyPlan.status == "RUNNING", CopyPlan.symbol.in_(DEFAULT_SPOT),
    ))
    return [{"id": row.id, "kind": kind(row), "name": row.leader, "symbol": row.symbol,
             "source_release": release(row), "version": row.spec.get("version", 1) if release(row) else None}
            for row in rows]


async def _source(db, owner, sid):
    row = await db.scalar(select(CopyPlan).options(lazyload("*")).where(
        CopyPlan.user_id == owner, CopyPlan.id == sid,
    ).execution_options(populate_existing=True))
    require(row and row.status == "RUNNING" and row.symbol in DEFAULT_SPOT, "disabled")
    return row


async def authorize(db, state, a, request_id, source_id, budget, *, resume=False, source_release=None):
    ctl = await db.get(Control, (a.owner, a.binding))
    require(armed(state, a, ctl) and a.allow_auto, "disabled")
    snapshot = await ready(db, state, a)
    require(0 < budget <= a.max_daily, "limit")
    plan = await db.get(Plan, request_id)
    if plan:
        require(plan.owner == a.owner and plan.binding == a.binding and plan.source_id == source_id
                and plan.budget == budget, "conflict")
        if not resume:
            require(plan.source_release == source_release, "conflict")
            return
        require(plan.status != "exited" and (plan.status == "paused" or plan.epoch != ctl.epoch), "conflict")
    else:
        require(not resume and not await db.scalar(scoped(Plan, a).where(
            Plan.source_id == source_id, Plan.status != "exited",
        )), "conflict")
    # Lock the local writer only for the watermark, never during a network call.
    sequence = await db.scalar(select(Wallet.sequence).where(Wallet.user_id == a.owner).with_for_update())
    source = await _source(db, a.owner, source_id)
    require(source_release == release(source) and await approved_definition(db, source, initialize=True), "conflict")
    if not plan:
        baseline = await inventory(db, a, snapshot, source.symbol)
        plan = Plan(id=request_id, owner=a.owner, binding=a.binding, source_id=source.id,
                    kind=kind(source), symbol=source.symbol, budget=budget, inventory_floor=baseline)
    require(plan.symbol == source.symbol and plan.kind == kind(source), "conflict")
    remaining = budget - (plan.used or 0)
    require(remaining > 0, "limit")
    await venue_risk.admit(db, state, a, allocation=remaining, ignore_plan=plan.id)
    plan.source_release, plan.grant_id = source_release, uuid4()
    plan.status, plan.cursor, plan.epoch = "active", sequence, ctl.epoch
    db.add(plan)
    audit(db, a, "plan_resume" if resume else "plan_authorize", request_id)
    await db.commit()


async def change(db, state, a, plan_id, action, session_id, *, source_release=None):
    plan = await db.scalar(scoped(Plan, a).where(Plan.id == plan_id))
    require(plan, "not_found")
    if action == "resume":
        return await authorize(db, state, a, plan_id, plan.source_id, plan.budget,
                               resume=True, source_release=source_release)
    require(plan.status != "exited" or action == "exit", "conflict")
    plan.status = "exited" if action == "exit" else "paused"
    audit(db, a, "plan_" + action, plan_id)
    await db.commit()
    if action == "exit" and await drain(db, state, a, session_id, plan_id):
        raise VenueError("unconfirmed")


def _fields(entry, plan, spec):
    data = entry.detail
    now = access.now()
    require(data.get("source") == "public" and data.get("symbol") == plan.symbol
            and 0 <= now - entry.occurred_at <= 60 and type(data.get("sample")) is int
            and 0 <= now - data["sample"] <= 60, "stale")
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


async def active_signal(db, a, ctl, pid, sequence, fields):
    plan = await db.get(Plan, pid, populate_existing=True)
    require(plan and a.allow_auto and plan.owner == a.owner and plan.binding == a.binding
            and plan.epoch == ctl.epoch and plan.status == "active", "disabled")
    source = await _source(db, a.owner, plan.source_id)
    require(plan.symbol == source.symbol and plan.kind == kind(source), "conflict")
    entry = await _next(db, plan)
    require(entry and entry.sequence == sequence, "conflict")
    require(release(source) == plan.source_release and await approved_definition(db, source), "conflict")
    if plan.source_release:
        require(entry.detail.get("strategy_release") == str(plan.source_release), "conflict")
    snapshot = await venue_accounts.latest(db, a)
    spec = _spot(snapshot, plan.symbol)
    require(_fields(entry, plan, spec) == fields, "conflict")
    # The cursor commits atomically with the order reservation.
    plan.cursor = sequence
    return plan


def _spot(snapshot, symbol):
    for spec in snapshot["instruments"]:
        if spec["product"] == "spot" and spec["symbol"] == symbol:
            return spec
    raise VenueError("unsupported")


async def _process(db, state, a, pid, grant_id):
    user = await access.locked_user(db, a.owner)
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    plan = await db.get(Plan, pid, populate_existing=True)
    if (not plan or plan.grant_id != grant_id or plan.status != "active"
            or not armed(state, a, ctl) or plan.epoch != ctl.epoch):
        return
    require(user and user.is_active and a.allow_auto and state.exchange_runtime.leader, "disabled")
    source = await _source(db, a.owner, plan.source_id)
    require(release(source) == plan.source_release, "conflict")
    entry = await _next(db, plan)
    if not entry:
        return
    if plan.source_release:
        require(entry.detail.get("strategy_release") == str(plan.source_release)
                and await approved_definition(db, source), "conflict")
    if entry.kind == "COPY_SELL":
        # Fetch actual fills and available funds before admitting an automated sale.
        await venue_accounts.sync(db, a)
    snapshot = await ready(db, state, a)
    fields = _fields(entry, plan, _spot(snapshot, plan.symbol))
    await submit(db, state, a, uuid5(pid, str(entry.sequence)), fields, plan_id=pid, sequence=entry.sequence)


async def _cycle(db, state, a):
    user = await access.locked_user(db, a.owner)
    ctl = await db.get(Control, (a.owner, a.binding))
    # A restored halt or exit must never replay an automatic cancellation.
    if not user or not ctl or await recovery_gate.held(db, a):
        return 0
    if ctl.halted or state.settings.live_kill_switch:
        if not ctl.halted:
            from .venue_control import set_control
            await set_control(db, state, a, False)
        return await drain(db, state, a)
    if not user.is_active:
        return 0
    plans = (await db.execute(scoped(Plan, a).with_only_columns(
        Plan.id, Plan.status, Plan.epoch, Plan.grant_id,
    ))).all()
    cancelled = {p.id for p in plans if p.status == "exited"}
    work = await venue_linked.outstanding(db, scoped(VenueOrder, a).where(
        VenueOrder.busy_until <= access.now(),
    ))
    failures = 0
    for rid, pid, status in work:
        try:
            await manage(db, state, a, rid, cancel=pid in cancelled and status in ("open", "partial"))
        except VenueError:
            failures += 1
            await db.rollback()
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    if not armed(state, a, ctl) or not a.allow_auto:
        return failures
    active = [p for p in plans if p.status == "active" and p.epoch == ctl.epoch]
    if active and a.private_stream:
        from .venue_streams import live_status

        if live_status(state, a)["phase"] != "live":
            return failures
    elif active:
        snapshot = await venue_accounts.latest(db, a)
        if not snapshot or access.now() - (snapshot.get("synced_at") or 0) >= 60:
            await venue_accounts.sync(db, a)
    for selected in active:
        try:
            await _process(db, state, a, selected.id, selected.grant_id)
            await db.commit()
        except VenueError:
            await db.rollback()
            await access.locked_user(db, a.owner)
            # A failed preflight from the previous grant must never pause a
            # subsequent approval, even when reusing the same plan and version.
            plan = await db.get(Plan, selected.id, populate_existing=True)
            if plan and plan.status == "active" and plan.grant_id == selected.grant_id:
                plan.status = "paused"
                audit(db, a, "plan_blocked", selected.id)
            await db.commit()
            failures += 1
    return failures


async def sweep(state):
    factory = state.db.session_factory
    try:
        configured = {(a.owner, a.binding): a for a in configured_accounts() if a.has_reader}
    except VenueError:
        return 0, 1
    if not configured:
        return 0, 0
    async with factory() as db:
        pairs = await db.execute(select(Control.owner, Control.binding).where(
            Control.binding.in_([binding for _, binding in configured]),
        ))
        accounts = [configured[pair] for pair in pairs if pair in configured]
    slots = asyncio.Semaphore(4)

    async def run(account):
        async with slots, factory() as db:
            return await _cycle(db, state, account)

    results = await asyncio.gather(*(run(a) for a in accounts), return_exceptions=True)
    return len(accounts), sum(1 if isinstance(result, BaseException) else result for result in results)
