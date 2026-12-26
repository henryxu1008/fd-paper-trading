"""Explicitly authorized real orders. No fallback to simulated fills or to another venue."""
from decimal import Decimal, InvalidOperation, ROUND_UP, localcontext
from uuid import UUID, uuid5

from sqlalchemy import String, cast, func, select

from . import access, order_history, recovery_gate, venue_accounts, venue_amend, venue_linked, venue_native, venue_risk
from .execution import TERMINAL, merge_receipt
from .venue_client_transport import GrantExpired, VenueError
from .venue_inventory import inventory
from .venue_control import (
    DENIED, Control, Plan, VenueOrder, armed, audit, execution_enabled, guard_identity, invalidate_access,
    fresh, operator, permit, ready, require_fresh_stream, scoped, target, verify,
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


def same_terms(current, rules):
    require(rules and rules["symbol"] == current["symbol"], "conflict")
    for field in ("tick", "step", "minimum", "min_notional", "contract_size"):
        default = "1" if field == "contract_size" else "0"
        require(Decimal(current.get(field) or default) == Decimal(rules.get(field, default)), "conflict")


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
    if "native" in fields:
        price = venue_native.validate(fields, spec)
    if not reducing:
        mark = amount(spec["mark_price"])
        require(abs(price - mark) <= mark * Decimal("0.05"), "limit")
    value = (size * price).quantize(Decimal("0.00000001"), rounding=ROUND_UP)
    require(value <= a.max_order, "limit")
    return value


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
        require(not await db.get(venue_amend.Amendment, (a.owner, rid)), "conflict")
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
        from .venue_plans import active_signal
        plan = await active_signal(db, a, ctl, plan_id, sequence, fields)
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
    cancelable = ("open", "partial", "unknown") if venue_amend.pending(order) else ("open", "partial")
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
    if order.plan_id:
        plan = await db.get(Plan, order.plan_id, populate_existing=True)
        require(plan and plan.status == "active" and plan.epoch == epoch
                and str(plan.grant_id) == (order.routing or {}).get("grant_id"), "disabled")
        if plan.kind == "strategy":
            from .strategy_decisions import approved_definition, release
            from .venue_plans import _source

            source = await _source(db, a.owner, plan.source_id, selling=order.fields["side"] == "SELL")
            require(plan.source_release and release(source) == plan.source_release and await approved_definition(db, source)
                    and str(plan.source_release) == (order.routing or {}).get("source_release"), "disabled")
    if not order.fields["reduce_only"]:
        require(fresh(await venue_accounts.latest(db, a)), "stale")
        own = {order.request_id}
        if (order.routing or {}).get("peer"):
            own.add(UUID(order.routing["peer"]))
        admission = await venue_risk.admit(db, state, a, dispatch=own)
    await db.commit()
    require(operator(state) and order.busy_until > access.now(), "disabled")
    if not order.fields["reduce_only"]:
        # An amendment retains the original order's daily charge.
        admission.verify(state, created_at=None if venue_amend.pending(order) else order.created_at)


async def transmit(db, state, a, order, client, operation, *, peer=None, epoch=None, session_id=None):
    runtime = state.exchange_runtime
    lease = runtime.lease
    rows = (order, peer) if peer else (order,)
    initial = {row.request_id: row.status for row in rows}
    revisions, before = {}, {}
    for row in rows:
        row.busy_until = access.now() + 45
        reviewed = row.terms_version
        row.revision = (row.revision or 0) + 1
        row.review_revision = reviewed if operation == "fetch" and reviewed else row.revision
        revisions[row.request_id] = row.revision
        audit(db, a, operation, row.request_id)
        if operation != "fetch" and row.status not in TERMINAL:
            if operation == "cancel":
                row.status = "cancel_pending"
            elif operation == "amend":
                row.status = "unknown"
            order_history.record(db, row, a.adapter, operation + "_intent", a.id)
        before[row.request_id] = order_history.state_of(row)
    await db.commit()
    error = None
    reply = None
    sent = False
    try:
        # Rotation or expiry during the durable intent commit invalidates the
        # reviewed credential set. A local refusal is not an ambiguous send.
        if operation in ("place", "amend"):
            await _dispatch_check(db, state, a, order, epoch, session_id)
        if operation == "cancel":
            require(execution_enabled(state), "disabled")
        require(permit(state, target(a.owner, a.id)) == permit(state, a), "conflict")
        require(not runtime.retired and runtime.lease == lease and (not runtime.scheduler or runtime.leader), "disabled")
        sent = True
        if operation == "place":
            reply = await client.place(order.client_id, order.fields)
        elif operation == "amend":
            reply = await venue_amend.send(client, order)
        elif operation == "fetch" and venue_amend.pending(order):
            reply = await client.amendment_status(order.fields, order.venue_order_id)
        elif "native" in order.fields:
            reply = await venue_linked.manage(client, operation, order, peer)
        else:
            args = (order.client_id, order.fields["product"], order.fields["symbol"], order.venue_order_id)
            reply = (await client.cancel(*args) if operation == "cancel"
                     else await client.fetch(*args, expected={**order.fields, "created_at": order.created_at}))
    except GrantExpired as exc:
        error, sent = exc, False
    except VenueError as exc:
        error = exc
    await access.locked_user(db, a.owner)
    if error and error.code in DENIED:
        await invalidate_access(db, a)
    for row in rows:
        await db.refresh(row, with_for_update=True)
        require(row.revision == revisions[row.request_id], "conflict")
        row.busy_until = 0
    if error and not sent and operation in ("amend", "cancel"):
        if operation == "amend":
            await venue_amend.not_sent(db, order)
        for row in rows:
            row.status = initial[row.request_id]
    if reply:
        try:
            if venue_amend.pending(order):
                if operation == "cancel":
                    # A cancellation can race an amendment. Acknowledge the
                    # request but read back the final size before settlement.
                    require(reply.venue_order_id == order.venue_order_id, "unconfirmed")
                else:
                    await venue_amend.settle(db, order, reply)
            elif "native" in order.fields:
                venue_linked.merge(rows, reply)
            else:
                merge_receipt(order, reply, order.fields["quantity"])
        except (VenueError, ArithmeticError, ValueError):
            error = VenueError("unconfirmed")
    elif not error:
        error = VenueError("unconfirmed")
    for row in rows:
        if row.status in TERMINAL:
            continue
        if error and operation == "place":
            definite = not sent or error.code in (*DENIED, "rejected")
            row.status = "rejected" if definite else "unknown"
        elif error and operation == "fetch" and row.status != "cancel_pending":
            # A failed lookup must not leave a stale open order eligible for new risk.
            row.status = "unknown"
    if any(row.status in ("submitting", "unknown") for row in rows):
        error = VenueError("unconfirmed")
    for row in rows:
        previous = before[row.request_id]
        if previous != order_history.state_of(row):
            row.review_revision = row.revision
        refused = error and not sent and operation != "fetch"
        await order_history.reconcile(
            db, row, a.adapter, "not_sent" if refused else operation, previous, account=a.id,
            failed=bool(error and not refused and row.status not in TERMINAL),
        )
        if Decimal(row.filled or "0") > (previous[1] or 0):
            await venue_accounts.invalidate_fill(db, a)
        audit(db, a, row.status, row.request_id)
        if operation in ("fetch", "cancel"):
            confirmed = (not error and not venue_amend.pending(row)
                         and (row.status in TERMINAL or operation == "fetch" and row.status in ("open", "partial")))
            await recovery_gate.receipt(db, a, row, confirmed=confirmed,
                                        changed=previous != order_history.state_of(row))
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
            if status not in ("open", "partial") and not (status == "unknown" and venue_amend.pending(order)):
                await manage(db, state, a, rid, session_id=session_id)
                await db.refresh(order)
            if order.status in ("open", "partial") or order.status == "unknown" and venue_amend.pending(order):
                await manage(db, state, a, rid, cancel=True, session_id=session_id)
        except VenueError:
            await db.rollback()
    # The selected leg can be terminal while its sibling is still pending.
    return await db.scalar(query.with_only_columns(func.count(VenueOrder.request_id)))
