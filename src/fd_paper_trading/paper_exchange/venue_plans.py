"""Explicit signal grants for public-quote sources. Grants are scoped to the current activation."""
import asyncio
from collections import defaultdict
from uuid import uuid4, uuid5

from sqlalchemy import select

from . import access, recovery_hold, venue_accounts, venue_linked, venue_risk, venue_signals
from .models import CopyPlan, Wallet
from .strategy_decisions import approved_definition, release
from .venue_adapter import DEFAULT_SPOT
from .venue_client_transport import VenueError, require
from .venue_config import configured_accounts
from .venue_inventory import inventory
from .venue_control import MAX_AGE, Control, Plan, VenueAudit, VenueOrder, armed, audit, fresh, ready, scoped
from .venue_orders import drain, manage, release_unsent, submit


async def last_blocks(db, account, paused_ids):
    """Use the last lifecycle event, independent of the overview's 30-entry activity window."""
    if not paused_ids:
        return {}
    log = VenueAudit
    rows = await db.scalars(scoped(log, account).where(
        log.request_id.in_(paused_ids),
        log.action.in_(("plan_authorize", "plan_resume", "plan_pause", "plan_exit", "plan_blocked")),
    ).distinct(log.request_id).order_by(log.request_id, log.id.desc()))
    return {r.request_id: dict(at=r.at, **r.diagnosis) for r in rows
            if r.action == "plan_blocked" and r.diagnosis}


async def sources(db, owner):
    rows = await db.scalars(select(CopyPlan).where(
        CopyPlan.user_id == owner, CopyPlan.status == "RUNNING", CopyPlan.symbol.in_(DEFAULT_SPOT),
    ))
    return [{"id": row.id, "kind": venue_signals.kind(row), "name": row.leader, "symbol": row.symbol,
             "source_release": release(row), "version": row.spec.get("version", 1) if release(row) else None}
            for row in rows]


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
    source = await venue_signals.source_for_grant(db, a.owner, source_id)
    require(source_release == release(source) and await approved_definition(db, source, initialize=True), "conflict")
    if not plan:
        baseline = await inventory(db, a, snapshot, source.symbol)
        plan = Plan(id=request_id, owner=a.owner, binding=a.binding, source_id=source.id,
                    kind=venue_signals.kind(source), symbol=source.symbol, budget=budget, inventory_floor=baseline)
    require(plan.symbol == source.symbol and plan.kind == venue_signals.kind(source), "conflict")
    if resume:
        await release_unsent(db, a, plan.id)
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


async def _process(db, state, a, pid, grant_id):
    user = await access.locked_user(db, a.owner)
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    plan = await db.get(Plan, pid, populate_existing=True)
    if (not plan or plan.grant_id != grant_id or plan.status != "active"
            or not armed(state, a, ctl) or plan.epoch != ctl.epoch):
        return
    require(user and user.is_active and a.allow_auto and state.exchange_runtime.leader, "disabled")
    entry = await venue_signals.granted_entry(db, plan)
    if not entry:
        return
    if entry.kind == "COPY_SELL":
        # Fetch actual fills and available funds before admitting an automated sale.
        await venue_accounts.sync(db, a)
    snapshot = await ready(db, state, a)
    fields = venue_signals.fields(entry, plan, snapshot)
    await submit(db, state, a, uuid5(pid, str(entry.sequence)), fields, plan_id=pid, sequence=entry.sequence)
    # An immediate fill invalidates the balance of this member. Let the next
    # sweep reconcile it before admitting another grant against the same funds.
    return not fresh(await venue_accounts.latest(db, a))


async def _maintain(db, state, a):
    """Always process outstanding orders and emergency stops before any portfolio reads."""
    user = await access.locked_user(db, a.owner)
    ctl = await db.get(Control, (a.owner, a.binding))
    # A restored halt or exit must never replay an automatic cancellation.
    if not user or not ctl or await recovery_hold.held(db, a):
        return 0, ()
    if ctl.halted or state.settings.live_kill_switch:
        if not ctl.halted:
            from .venue_control import set_control
            await set_control(db, state, a, False)
        return await drain(db, state, a), ()
    if not user.is_active:
        return 0, ()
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
        return failures, ()
    return failures, [p for p in plans if p.status == "active" and p.epoch == ctl.epoch]


async def _refresh_member(db, state, a):
    """Keep every trading balance in the owner's risk calculation current."""
    if not a.has_reader or await recovery_hold.held(db, a):
        return False
    if a.private_stream:
        # The stream worker owns both refreshes and receipt reconciliation.
        from .venue_streams import live_status

        if live_status(state, a)["phase"] != "live":
            return False
    snapshot = await venue_accounts.latest(db, a)
    if snapshot and "syncing" in snapshot.get("changes", ()):
        return False
    if a.private_stream:
        return fresh(snapshot)
    age = access.now() - ((snapshot or {}).get("synced_at") or 0)
    changes = (snapshot or {}).get("changes", ())
    if not snapshot or age >= MAX_AGE // 2 or "sync_failed" in changes or "resync_fill" in changes:
        await venue_accounts.sync(db, a)
        snapshot = await venue_accounts.latest(db, a)
    # Catch-up can commit a valid prefix without reaching the latest balance.
    # A real discrepancy still goes through the plan's normal blocking checks.
    return bool(snapshot and snapshot.get("changes") != ["incomplete"])


async def _dispatch(db, state, a, active):
    failures = 0
    for selected in active:
        try:
            refresh = await _process(db, state, a, selected.id, selected.grant_id)
            await db.commit()
            if refresh:
                return failures, True
        except VenueError as error:
            await db.rollback()
            await access.locked_user(db, a.owner)
            # A failed preflight from the previous grant must never pause a
            # subsequent approval, even when reusing the same plan and version.
            plan = await db.get(Plan, selected.id, populate_existing=True)
            if plan and plan.status == "active" and plan.grant_id == selected.grant_id:
                plan.status = "paused"
                audit(db, a, "plan_blocked", selected.id, refusal=error)
            await db.commit()
            failures += 1
    return failures, False


async def sweep(state):
    factory = state.db.session_factory
    try:
        configured = configured_accounts()
    except VenueError:
        return 0, 1
    readers = {(a.owner, a.binding): a for a in configured if a.has_reader}
    if not readers:
        return 0, 0
    portfolios = defaultdict(list)
    for a in configured:
        portfolios[a.owner].append(a)
    controlled = defaultdict(list)
    async with factory() as db:
        pairs = await db.execute(select(Control.owner, Control.binding).where(
            Control.binding.in_([binding for _, binding in readers]),
        ))
        for pair in pairs:
            if pair in readers:
                controlled[pair.owner].append(readers[pair])
    slots = asyncio.Semaphore(4)

    async def run(fn, account, *args):
        async with slots, factory() as db:
            return await fn(db, state, account, *args)

    async def cycle(owner, accounts):
        # The admission scope is the whole owner, not just bindings with a
        # Control row. Finish sibling refreshes before preparing any signal.
        results = await asyncio.gather(*(run(_maintain, a) for a in accounts), return_exceptions=True)
        failures, active = 0, []
        for a, result in zip(accounts, results, strict=True):
            if isinstance(result, BaseException):
                failures += 1
                continue
            count, plans = result
            failures += count
            if plans:
                active.append((a, plans))
        if not active:
            return failures
        members = venue_risk.members(portfolios[owner])
        checks = await asyncio.gather(*(run(_refresh_member, a) for a in members.values()), return_exceptions=True)
        if not all(ok is True for ok in checks):
            return failures + sum(isinstance(ok, BaseException) for ok in checks)
        # Serialize one owner's placements to avoid racing another member's
        # sale sync or durable intent. Other owners continue independently.
        for a, plans in active:
            count, refresh = await run(_dispatch, a, plans)
            failures += count
            if refresh:
                break
        return failures

    results = await asyncio.gather(*(cycle(uid, group) for uid, group in controlled.items()), return_exceptions=True)
    return sum(map(len, controlled.values())), sum(1 if isinstance(r, BaseException) else r for r in results)
