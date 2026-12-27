"""Explicitly authorized real orders. No fallback to simulated fills or to another venue."""
from decimal import Decimal, localcontext
from uuid import UUID, uuid5

from sqlalchemy import String, cast, func, select

from . import (
    access, order_history, venue_amendment, venue_lifecycle, venue_linked, venue_native, venue_risk, venue_signals,
)
from .order_receipts import TERMINAL
from .venue_control import (
    armed, execution_enabled, fresh, guard_identity, invalidate_access, operator, permit, ready,
    relock, require_fresh_stream, target, verify,
)
from .venue_errors import DENIED, GrantExpired, VenueError, require
from .venue_inventory import inventory
from .venue_models import Amendment, Control, Plan, VenueOrder, audit, scoped
from .venue_snapshots import latest
from .venue_terms import amount, instrument, same_terms, valuation


async def reserve(db, state, a, fields, snapshot, plan):
    with localcontext() as ctx:
        ctx.prec = 76
        value = valuation(a, fields, snapshot)
    if not fields["reduce_only"]:
        await venue_risk.admit(db, state, a, new=value, automatic=plan is not None)
    if plan:
        require(plan.used + value <= plan.budget, "limit")
        if fields["side"] == "SELL":
            await inventory(db, a, snapshot, plan.symbol, selling=plan.id, quantity=amount(fields["quantity"]))
        plan.used += value
    return value


async def release_unsent(db, a, plan_id, *, request_id=None):
    """Settle once under the owner lock, including pre-upgrade receipts on explicit resume."""
    plan = await db.scalar(scoped(Plan, a).where(Plan.id == plan_id).with_for_update())
    require(plan, "conflict")
    change = order_history.OrderChange
    # A rejection alone may have come from the exchange. Only a durable
    # local refusal of the placement proves the budget was never spent.
    proof = select(change.id).where(
        change.owner == a.owner, change.origin == "live",
        change.reference == cast(VenueOrder.request_id, String),
        change.operation == "not_sent", change.status == "rejected", change.venue_order_id.is_(None),
    ).exists()
    query = scoped(VenueOrder, a).where(
        VenueOrder.plan_id == plan_id, VenueOrder.status == "rejected", VenueOrder.venue_order_id.is_(None),
        VenueOrder.routing["budget_released"].astext.is_(None), proof,
    )
    if request_id is not None:
        query = query.where(VenueOrder.request_id == request_id)
    for order in await db.scalars(query.with_for_update()):
        require(Decimal(order.filled or "0") == 0 and 0 < order.notional <= plan.used, "conflict")
        plan.used -= order.notional
        order.routing = {**(order.routing or {}), "budget_released": True}
        audit(db, a, "plan_release", order.request_id)


async def duplicate(db, a, rid, fields, plan_id):
    order = await db.get(VenueOrder, (a.owner, rid))
    if not order:
        require(not await db.get(Amendment, (a.owner, rid)), "conflict")
        return False
    route = order.routing or {}
    require(not (route.get("peer") and route.get("member") == "stop_loss"), "conflict")
    require(order.binding == a.binding and route.get("original", order.fields) == fields
            and order.plan_id == plan_id, "conflict")
    return True


async def submit(db, state, a, rid, fields, *, session_id=None, plan_id=None, sequence=None):
    if await duplicate(db, a, rid, fields, plan_id):
        return
    ctl = await db.get(Control, (a.owner, a.binding))
    require(armed(state, a, ctl), "disabled")
    epoch = ctl.epoch
    if "native" in fields:
        require(session_id is not None and plan_id is None, "permissions")
        current = await ready(db, state, a)
        with localcontext() as ctx:
            ctx.prec = 80
            valuation(a, fields, current)
    await db.commit()
    async with guard_identity(db, a):
        client = await verify(a, True)
        rules = await client.preflight(fields)
    await relock(db, state, a, session_id)
    if await duplicate(db, a, rid, fields, plan_id):
        return
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    require(armed(state, a, ctl) and ctl.epoch == epoch, "disabled")
    snapshot = await ready(db, state, a, reduce=fields["reduce_only"])
    if not fields["reduce_only"]:
        current = instrument(snapshot, fields)
        same_terms(current, rules)
        if "native" in fields:
            venue_native.feature(rules, fields["native"]["kind"])
    plan = None
    if plan_id:
        plan = await venue_signals.reserve_signal(db, a, ctl, plan_id, sequence, fields, snapshot)
    else:
        require(session_id is not None, "permissions")
    value = await reserve(db, state, a, fields, snapshot, plan)
    # A stream can invalidate this view while budget and inventory queries
    # yield. Make the final admission check before committing the intent.
    if not fields["reduce_only"]:
        require_fresh_stream(state, a)
    now = access.now()
    order = VenueOrder(owner=a.owner, binding=a.binding, request_id=rid, fields=fields, plan_id=plan_id,
                       client_id=uuid5(rid, a.binding).hex, created_at=now, notional=value, status="submitting")
    if plan:
        order.routing = {"signal_sequence": sequence, "grant_id": str(plan.grant_id),
                         "source_release": str(plan.source_release) if plan.source_release else None}
    peer = await venue_linked.attach(db, a, order)
    db.add(order)
    await transmit(db, state, a, order, client, "place", peer=peer, epoch=epoch, session_id=session_id)


async def manage(db, state, a, rid: UUID, *, cancel=False, session_id=None):
    order = await db.get(VenueOrder, (a.owner, rid))
    require(order and order.binding == a.binding, "not_found")
    if order.status in TERMINAL:
        return
    require(order.busy_until <= access.now(), "busy")
    revision = order.revision
    identified = order.venue_order_id or (order.routing or {}).get("group_id")
    cancelable = ("open", "partial", "unknown") if venue_amendment.pending(order) else ("open", "partial")
    require(not cancel or identified and order.status in cancelable, "unconfirmed")
    require(not cancel or execution_enabled(state), "disabled")
    await db.commit()
    async with guard_identity(db, a):
        client = await verify(a, cancel)
    await relock(db, state, a, session_id, managing=True)
    await db.refresh(order, with_for_update=True)
    if order.status in TERMINAL:
        return
    require(order.busy_until <= access.now(), "busy")
    require(order.revision == revision, "conflict")
    if cancel:
        require(execution_enabled(state), "disabled")
        require(order.status in cancelable, "unconfirmed")
        if session_id is None:
            ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
            plan = await db.get(Plan, order.plan_id, populate_existing=True) if order.plan_id else None
            require((ctl and ctl.halted) or (plan and plan.status == "exited"), "disabled")
    order, peer = await venue_linked.group(db, order)
    require(not peer or max(order.busy_until, peer.busy_until) <= access.now(), "busy")
    await transmit(db, state, a, order, client, "cancel" if cancel else "fetch", peer=peer)


async def _dispatch_check(db, state, a, order, epoch, session_id):
    """Revocation can commit while the intent becomes durable. Never lock across network I/O."""
    await relock(db, state, a, session_id)
    ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
    require(armed(state, a, ctl) and ctl.epoch == epoch, "disabled")
    signal = None
    # Automatic grants are for spot signals. They cannot take the manual
    # reduce-only path, which intentionally omits new-risk admission.
    require(not order.plan_id or not order.fields["reduce_only"], "conflict")
    if not order.fields["reduce_only"]:
        snapshot = await latest(db, a)
        require(fresh(snapshot), "stale")
        if order.plan_id:
            signal = await venue_signals.dispatch_signal(db, a, ctl, order, snapshot)
        own = {order.request_id}
        if (order.routing or {}).get("peer"):
            own.add(UUID(order.routing["peer"]))
        admission = await venue_risk.admit(db, state, a, dispatch=own)
    await db.commit()
    require(operator(state) and order.busy_until > access.now(), "disabled")
    if not order.fields["reduce_only"]:
        # An amendment retains the original order's daily charge.
        admission.verify(state, created_at=None if venue_amendment.pending(order) else order.created_at)
    return signal


def _request(client, operation, order, peer):
    """Build exactly one client call without yielding after the final dispatch check."""
    if operation == "place":
        return client.place(order.client_id, order.fields)
    if operation == "amend":
        update = venue_amendment.pending(order)
        return client.amend(order.client_id, order.venue_order_id, UUID(update["request_id"]).hex,
                            venue_amendment.candidate(order, update), order.fields)
    if operation == "fetch" and venue_amendment.pending(order):
        return client.amendment_status(order.fields, order.venue_order_id)
    if "native" in order.fields:
        route = order.routing or {}
        original = route.get("original", order.fields)
        return client.manage_native(
            operation, order.client_id, dict(original, created_at=order.created_at),
            oid=order.venue_order_id, group=route.get("group_id"),
            peer=peer.venue_order_id if peer else None, member=route.get("member"),
        )
    args = (order.client_id, order.fields["product"], order.fields["symbol"], order.venue_order_id)
    if operation == "cancel":
        return client.cancel(*args)
    return client.fetch(*args, expected={**order.fields, "created_at": order.created_at})


async def transmit(db, state, a, order, client, operation, *, peer=None, epoch=None, session_id=None):
    runtime = state.exchange_runtime
    lease = runtime.lease
    rows = (order, peer) if peer else (order,)
    attempts = venue_lifecycle.stage(db, a, operation, rows)
    await db.commit()
    error = None
    reply = None
    sent = False
    try:
        # Rotation or expiry during the durable intent commit invalidates the
        # reviewed credential set. A local refusal is not an ambiguous send.
        signal = None
        if operation in ("place", "amend"):
            signal = await _dispatch_check(db, state, a, order, epoch, session_id)
        if operation == "cancel":
            require(execution_enabled(state), "disabled")
        require(permit(state, target(a.owner, a.id)) == permit(state, a), "conflict")
        require(not runtime.retired and runtime.lease == lease and (not runtime.scheduler or runtime.leader), "disabled")
        # Reading the final configuration can cross a clock boundary too.
        # No further lookup or suspension may intervene before invoking place().
        if operation == "place" and order.plan_id:
            require(signal is not None, "conflict")
            venue_signals.check_age(signal)
        sent = True
        reply = await _request(client, operation, order, peer)
    except GrantExpired as exc:
        error, sent = exc, False
    except VenueError as exc:
        error = exc
    await access.locked_user(db, a.owner)
    if error and error.code in DENIED:
        await invalidate_access(db, a)
    error = await venue_lifecycle.settle(db, a, operation, attempts, reply=reply, error=error, sent=sent)
    if error and not sent and operation == "place" and order.plan_id:
        await release_unsent(db, a, order.plan_id, request_id=order.request_id)
    if any(row.status == "unknown" for row in rows):
        await venue_risk.unresolved(db, a)
    await db.commit()
    if error:
        raise error


async def drain(db, state, a, session_id=None, plan_id=None):
    """Halt is durable first. Reconcile each outstanding intent before retrying a cancel."""
    query = scoped(VenueOrder, a).where(VenueOrder.status.not_in(TERMINAL))
    if plan_id:
        query = query.where(VenueOrder.plan_id == plan_id)
    work = await venue_linked.outstanding(db, query.order_by(VenueOrder.created_at))
    await db.commit()
    for rid, _, status in work:
        try:
            order = await db.get(VenueOrder, (a.owner, rid), populate_existing=True)
            if status not in ("open", "partial") and not (status == "unknown" and venue_amendment.pending(order)):
                await manage(db, state, a, rid, session_id=session_id)
                await db.refresh(order)
            if order.status in ("open", "partial") or order.status == "unknown" and venue_amendment.pending(order):
                await manage(db, state, a, rid, cancel=True, session_id=session_id)
        except VenueError:
            await db.rollback()
    # The selected leg can be terminal while its sibling is still pending.
    return await db.scalar(query.with_only_columns(func.count(VenueOrder.request_id)))
