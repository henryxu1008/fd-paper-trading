"""Crash-safe amendments to a single manual, ordinary spot limit."""
from decimal import Decimal, localcontext

from . import access, venue_native, venue_risk
from .venue_amendment import candidate, pending
from .venue_control import armed, guard_identity, ready, relock, require_fresh_stream, verify
from .venue_errors import require
from .venue_models import Amendment, Control, VenueOrder
from .venue_orders import transmit
from .venue_terms import amount, instrument, same_terms, valuation


def _check(order, account, revision, params, snapshot):
    require(order.terms_version == revision and not pending(order), "conflict")
    require(order.busy_until <= access.now(), "busy")
    require(order.status in ("open", "partial") and order.venue_order_id, "unconfirmed")
    require(not order.plan_id and order.fields["product"] == "spot" and not order.fields.get("native"), "unsupported")
    new = candidate(order, params)
    spec = instrument(snapshot, new)
    require(Decimal(order.filled or "0") < amount(new["quantity"]) <= amount(order.fields["quantity"]), "limit")
    features = []
    if amount(new["quantity"]) != amount(order.fields["quantity"]):
        features.append("amend_quantity")
    if amount(new["price"]) != amount(order.fields["price"]):
        features.append("amend_price")
    require(features, "invalid")
    for name in features:
        venue_native.feature(spec, name)
    with localcontext() as ctx:
        ctx.prec = 80
        # Size means total, including all fills. Never increase the original
        # reservation, even across multiple price changes and partial fills.
        value = valuation(account, new, snapshot)
        require(value <= order.notional, "limit")
    return new, spec, features


async def submit(db, state, account, target, request_id, revision, params, session_id):
    require(session_id, "permissions")
    epoch = None
    for step in range(2):
        order = await db.get(VenueOrder, (account.owner, target), populate_existing=True, with_for_update=True)
        require(order and order.binding == account.binding, "not_found")
        attempt = await db.get(Amendment, (account.owner, request_id), populate_existing=True)
        if attempt:
            require(attempt.target == target and attempt.revision == revision and attempt.proposed == params, "conflict")
            require(attempt.status != "not_sent", "conflict")
            require(attempt.status == "confirmed", "unconfirmed")
            return
        require(not await db.get(VenueOrder, (account.owner, request_id)), "conflict")
        ctl = await db.get(Control, (account.owner, account.binding), populate_existing=True)
        require(armed(state, account, ctl) and (not step or ctl.epoch == epoch), "disabled")
        snapshot = await ready(db, state, account)
        proposed, spec, features = _check(order, account, revision, params, snapshot)
        if step:
            break
        epoch = ctl.epoch
        await db.commit()
        async with guard_identity(db, account):
            client = await verify(account, True)
            rules = await client.preflight(proposed)
        await relock(db, state, account, session_id)
    # Repricing retains the original reservation. Do not count it twice.
    await venue_risk.admit(db, state, account)
    same_terms(spec, rules)
    for name in features:
        venue_native.feature(rules, name)
    require_fresh_stream(state, account)
    previous = {k: order.fields[k] for k in ("quantity", "price")}
    db.add(Amendment(owner=account.owner, request_id=request_id, target=target, revision=revision,
                     previous=previous, proposed=params, at=access.now(), status="pending"))
    order.routing = {**(order.routing or {}), "pending": dict(params, request_id=str(request_id))}
    await transmit(db, state, account, order, client, "amend", epoch=epoch, session_id=session_id)
