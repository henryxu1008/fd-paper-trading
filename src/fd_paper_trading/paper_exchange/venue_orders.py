"""Explicitly authorized real orders. No fallback to simulated fills or to another venue."""
from decimal import Decimal, InvalidOperation, ROUND_UP, localcontext
from uuid import UUID, uuid5

from sqlalchemy import func, select

from . import access, order_history, venue_accounts
from .execution import TERMINAL, merge_receipt
from .venue_client import VenueError
from .venue_inventory import inventory
from .venue_control import (
    DENIED, Control, Plan, VenueOrder, armed, audit, execution_enabled, guard_identity, invalidate_access,
    permit, ready, require_fresh_stream, scoped, target, verify,
)


def require(value, code="invalid"):
    if not value:
        raise VenueError(code)


def amount(value):
    try:
        n = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise VenueError("invalid") from None
    require(n.is_finite() and n > 0 and -18 <= n.adjusted() <= 18)
    return n


def instrument(snapshot, fields):
    for item in snapshot.get("instruments", []):
        if all(item.get(k) == fields[k] for k in ("symbol", "product", "margin_mode", "position_mode")):
            require(amount(fields["leverage"]) == amount(item["leverage"]), "stale")
            return item
    raise VenueError("unsupported")


def valuation(a, fields, snapshot):
    """Size contracts in native units. Never switch account margin or position mode."""
    require(a.adapter.supports(fields["product"], fields["symbol"]), "unsupported")
    spec = instrument(snapshot, fields)
    qty, price = amount(fields["quantity"]), amount(fields["price"])
    require(fields["position_mode"] == "net", "unsupported")
    require(qty >= amount(spec["minimum"]) and qty % amount(spec["step"]) == 0)
    require(price % amount(spec["tick"]) == 0)
    size = qty * amount(spec["contract_size"])
    require(size * price >= Decimal(spec.get("min_notional") or "0"), "limit")
    reducing = fields["reduce_only"]
    if fields["product"] == "swap":
        require(a.allow_swap and a.venue == "okx" and fields["margin_mode"] in ("isolated", "cross"), "disabled")
        positions = [p for p in snapshot["positions"] if p["symbol"] == fields["symbol"]
                     and p["margin_mode"] == fields["margin_mode"]]
        if reducing:
            # The venue's reduce-only instruction remains mandatory, including
            # when the last known position has changed since the snapshot.
            side = "LONG" if fields["side"] == "SELL" else "SHORT"
            require(any(p["side"] == side and qty <= amount(p["quantity"]) for p in positions), "limit")
        else:
            require(amount(fields["leverage"]) <= a.max_leverage, "limit")
            for p in snapshot["positions"]:
                require(p.get("margin_ratio") and amount(p["margin_ratio"]) > Decimal("1.2"), "limit")
    else:
        require(not reducing and fields["margin_mode"] == "cash" and amount(fields["leverage"]) == 1)
    if not reducing:
        mark = amount(spec["mark_price"])
        require(abs(price - mark) <= mark * Decimal("0.05"), "limit")
    value = (size * price).quantize(Decimal("0.00000001"), rounding=ROUND_UP)
    require(value <= a.max_order, "limit")
    return value


async def reserve(db, a, fields, snapshot, plan):
    with localcontext() as ctx:
        ctx.prec = 76
        value = valuation(a, fields, snapshot)
    if not fields["reduce_only"]:
        now = access.now()
        used = await db.scalar(select(func.sum(VenueOrder.notional)).where(
            VenueOrder.owner == a.owner, VenueOrder.binding == a.binding,
            VenueOrder.created_at >= now - now % 86400, VenueOrder.status != "rejected",
            VenueOrder.fields["reduce_only"].as_boolean().is_(False),
        ))
        require(value + (used or 0) <= a.max_daily, "limit")
    if plan:
        require(plan.used + value <= plan.budget, "limit")
        if fields["side"] == "SELL":
            await inventory(db, a, snapshot, plan.symbol, selling=plan.id, quantity=amount(fields["quantity"]))
        plan.used += value
    return value


async def relock(db, state, a, session_id, *, managing=False):
    # A remote permission lookup may have taken seconds. Recheck revocation,
    # configuration, account activation and the caller after reacquiring the lock.
    user = await access.locked_user(db, a.owner)
    require(user, "disabled")
    if not user.is_active:
        # A frozen login must not prevent a previously requested emergency
        # stop. Only the elected worker can finish that specific operation.
        ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
        require(managing and session_id is None and ctl and ctl.halted, "disabled")
    if session_id is not None:
        require(await access.valid(db, state.exchange_instance, a.owner, session_id), "disabled")
    else:
        require(state.exchange_runtime.leader, "disabled")
    require(permit(state, target(a.owner, a.id)) == permit(state, a), "conflict")


async def duplicate(db, a, rid, fields, plan_id):
    order = await db.get(VenueOrder, (a.owner, rid))
    if not order:
        return False
    require(order.binding == a.binding and order.fields == fields and order.plan_id == plan_id, "conflict")
    return True


async def submit(db, state, a, rid, fields, *, session_id=None, plan_id=None, sequence=None):
    if await duplicate(db, a, rid, fields, plan_id):
        return
    ctl = await db.get(Control, (a.owner, a.binding))
    require(armed(state, a, ctl), "disabled")
    epoch = ctl.epoch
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
        require(rules and rules["symbol"] == fields["symbol"], "conflict")
        for field in ("tick", "step", "minimum", "min_notional", "contract_size"):
            default = "1" if field == "contract_size" else "0"
            require(Decimal(current.get(field) or default) == Decimal(rules.get(field, default)), "conflict")
    plan = None
    if plan_id:
        from .venue_plans import active_signal
        plan = await active_signal(db, a, ctl, plan_id, sequence, fields)
    else:
        require(session_id is not None, "permissions")
    value = await reserve(db, a, fields, snapshot, plan)
    # A stream can invalidate this view while budget and inventory queries
    # yield. Make the final admission check before committing the intent.
    if not fields["reduce_only"]:
        require_fresh_stream(state, a)
    now = access.now()
    order = VenueOrder(owner=a.owner, binding=a.binding, request_id=rid, fields=fields, plan_id=plan_id,
                       client_id=uuid5(rid, a.binding).hex, created_at=now, notional=value, status="submitting")
    db.add(order)
    await transmit(db, state, a, order, client, "place")


async def manage(db, state, a, rid: UUID, *, cancel=False, session_id=None):
    order = await db.get(VenueOrder, (a.owner, rid))
    require(order and order.binding == a.binding, "not_found")
    if order.status in TERMINAL:
        return
    require(order.busy_until <= access.now(), "busy")
    require(not cancel or order.venue_order_id and order.status in ("open", "partial"), "unconfirmed")
    require(not cancel or execution_enabled(state), "disabled")
    await db.commit()
    async with guard_identity(db, a):
        client = await verify(a, cancel)
    await relock(db, state, a, session_id, managing=True)
    await db.refresh(order, with_for_update=True)
    if order.status in TERMINAL:
        return
    require(order.busy_until <= access.now(), "busy")
    if cancel:
        require(execution_enabled(state), "disabled")
        require(order.status in ("open", "partial"), "unconfirmed")
        if session_id is None:
            ctl = await db.get(Control, (a.owner, a.binding), populate_existing=True)
            plan = await db.get(Plan, order.plan_id, populate_existing=True) if order.plan_id else None
            require((ctl and ctl.halted) or (plan and plan.status == "exited"), "disabled")
        order.status = "cancel_pending"
    await transmit(db, state, a, order, client, "cancel" if cancel else "fetch")


async def transmit(db, state, a, order, client, operation):
    order.busy_until = access.now() + 45
    order.revision = (order.revision or 0) + 1
    revision = order.revision
    audit(db, a, operation, order.request_id)
    if operation != "fetch":
        order_history.record(db, order, a.adapter, operation + "_intent", a.id)
    before = order_history.state_of(order)
    await db.commit()
    error = None
    reply = None
    sent = False
    try:
        # Rotation or expiry during the durable intent commit invalidates the
        # reviewed credential set. A local refusal is not an ambiguous send.
        require(permit(state, target(a.owner, a.id)) == permit(state, a), "conflict")
        sent = True
        if operation == "place":
            reply = await client.place(order.client_id, order.fields)
        else:
            args = (order.client_id, order.fields["product"], order.fields["symbol"], order.venue_order_id)
            reply = (await client.cancel(*args) if operation == "cancel"
                     else await client.fetch(*args, expected={**order.fields, "created_at": order.created_at}))
    except VenueError as exc:
        error = exc
        if exc.code in DENIED:
            # Preserve owner-before-order lock order. Store the denial even
            # when the lookup below must report an ambiguous order outcome.
            await access.locked_user(db, a.owner)
            await invalidate_access(db, a)
    await access.locked_user(db, a.owner)
    await db.refresh(order, with_for_update=True)
    if order.revision != revision:
        raise VenueError("conflict")
    order.busy_until = 0
    if reply:
        try:
            merge_receipt(order, reply, order.fields["quantity"])
        except (ArithmeticError, ValueError):
            error = VenueError("unconfirmed")
    if error and operation == "place":
        definite = not sent or error.code in (*DENIED, "rejected")
        order.status = "rejected" if definite else "unknown"
    elif error and operation == "fetch" and order.status != "cancel_pending":
        # A failed lookup must not leave a stale open order eligible for new risk.
        order.status = "unknown"
    if order.status in ("submitting", "unknown"):
        error = VenueError("unconfirmed")
    await order_history.reconcile(
        db, order, a.adapter, operation, before, account=a.id,
        failed=bool(error and order.status != "rejected"),
    )
    if Decimal(order.filled or "0") > (before[1] or 0):
        await venue_accounts.invalidate_fill(db, a)
    audit(db, a, order.status, order.request_id)
    await db.commit()
    if error:
        raise error


async def drain(db, state, a, session_id=None, plan_id=None):
    """Halt is durable first. Reconcile each outstanding intent before retrying a cancel."""
    query = scoped(VenueOrder, a).where(VenueOrder.status.not_in(TERMINAL))
    if plan_id:
        query = query.where(VenueOrder.plan_id == plan_id)
    work = (await db.execute(query.with_only_columns(
        VenueOrder.request_id, VenueOrder.status,
    ).order_by(VenueOrder.created_at))).all()
    await db.commit()
    remaining = 0
    for rid, status in work:
        try:
            if status not in ("open", "partial"):
                await manage(db, state, a, rid, session_id=session_id)
            order = await db.get(VenueOrder, (a.owner, rid), populate_existing=True)
            if order.status in ("open", "partial"):
                await manage(db, state, a, rid, cancel=True, session_id=session_id)
            remaining += order.status not in TERMINAL
        except VenueError:
            remaining += 1
            await db.rollback()
    return remaining
