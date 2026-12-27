"""Portfolio admission for manual, automated and amended external orders.

All writers and all decisions use the same owner lock. Read fresh ORM state
after any network call. No reservation cache, counters or background budget reset.
"""
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, ROUND_UP, localcontext
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text

from . import access, venue_accounts
from .execution import TERMINAL
from .portfolio_risk import CENT_FRACTION, ZERO, Limits, Portfolio
from .quant_models import PortfolioPolicy
from .venue_accounts import VenueEvent, VenueSnapshot
from .venue_book import money
from .venue_client_transport import VenueError, require
from .venue_control import (
    MAX_AGE, UNCERTAIN, Control, Plan, VenueOrder, armed, audit, fresh, permit, require_fresh_stream, revoke_authorizations,
)

# A single bad sample already closes admission. Sustained failure requires
# owner review even after connectivity returns.
FAULTS = 3


def members(configured):
    return {a.binding: a for a in configured if a.trade_requested}


@dataclass(frozen=True)
class Admission:
    owner: UUID
    day: int
    permits: dict[str, str]
    timestamps: tuple[int, ...]

    def verify(self, state, *, created_at=None):
        """No awaits between this last check and dispatch to the client."""
        now = access.now()
        require(now // 86400 == self.day and (created_at is None or created_at // 86400 == self.day), "stale")
        require(all(0 <= now - stamp <= MAX_AGE for stamp in self.timestamps), "stale")
        active = members(venue_accounts.accounts(self.owner))
        require(self.permits == {key: permit(state, a) for key, a in active.items()}, "conflict")
        for a in active.values():
            require_fresh_stream(state, a)


def _key(binding, fields, oid):
    return binding, fields["product"], fields["symbol"], oid


async def _commitments(db, uid, bindings, book, dispatch):
    """One local list reserves its worst leg, including when only the stop survives."""
    active = list(await db.scalars(select(VenueOrder).where(
        VenueOrder.owner == uid, VenueOrder.status.not_in(TERMINAL),
    ).execution_options(populate_existing=True)))
    known = {o.request_id: o for o in active}
    peers = {UUID(o.routing["peer"]) for o in active if (o.routing or {}).get("peer")} - known.keys()
    if peers:
        for peer in await db.scalars(select(VenueOrder).where(
            VenueOrder.owner == uid, VenueOrder.request_id.in_(peers),
        ).execution_options(populate_existing=True)):
            known[peer.request_id] = peer
    originals, seen = {}, set()
    for order in active:
        rid, route = order.request_id, order.routing or {}
        if order.binding not in bindings:
            book.reasons.add("membership")
        if rid not in dispatch and (order.status in UNCERTAIN or route.get("pending")):
            book.reasons.add("uncertain")
        if order.venue_order_id:
            key = _key(order.binding, order.fields, order.venue_order_id)
            if key in originals:
                book.reasons.add("uncertain")
            originals[key] = order
        if rid in seen:
            continue
        value = order.notional
        if route.get("peer"):
            peer = known.get(UUID(route["peer"]))
            if not peer or peer.binding != order.binding or (peer.routing or {}).get("peer") != str(rid):
                book.reasons.add("uncertain")
            else:
                value = max(value, peer.notional)
                seen.add(peer.request_id)
        elif order.filled and not route.get("pending"):
            qty, filled = Decimal(order.fields["quantity"]), Decimal(order.filled)
            if not 0 <= filled <= qty or not qty:
                book.reasons.add("uncertain")
            else:
                value = (value * (qty - filled) / qty).quantize(CENT_FRACTION, rounding=ROUND_UP)
        book.pending_order(order.fields["symbol"], ZERO if order.fields.get("reduce_only") else value)

    # Include orders created outside this application. Only a scoped native
    # order number or an already verified import link can suppress a duplicate.
    pending = select(VenueEvent.binding, VenueEvent.data).where(
        VenueEvent.user_id == uid, VenueEvent.binding.in_(bindings), venue_accounts._unresolved(),
    )
    for binding, event in await db.execute(pending):
        local = originals.get(_key(binding, event, event["id"]))
        if not local and event.get("request_id"):
            local = known.get(UUID(event["request_id"]))
        if local is None:
            book.imported(binding, event)
        elif local.request_id in dispatch:
            continue
        elif (local.binding != binding or event["status"] != local.status
              or any(event.get(k) != local.fields[k] for k in ("symbol", "product", "side"))
              or any(event.get(k) is None or Decimal(event[k]) != Decimal(local.fields[k])
                     for k in ("price", "quantity"))
              or Decimal(event.get("filled") or 0) != Decimal(local.filled or 0)):
            book.reasons.add("uncertain")

    return sorted((str(o.request_id), o.terms_version, o.status, o.filled) for o in active)


async def _daily(db, uid, book, now):
    o = VenueOrder
    # Rejected native siblings cannot release an accepted list's budget.
    rows = await db.execute(select(
        o.binding, func.sum(o.notional), func.sum(o.notional).filter(o.plan_id.is_not(None)),
    ).where(
        o.owner == uid, o.created_at >= now - now % 86400,
        or_(o.status != "rejected", o.routing["group_id"].astext.is_not(None)),
        o.fields["reduce_only"].as_boolean().is_(False),
    ).group_by(o.binding))
    used = {}
    for binding, total, auto in rows:
        book.daily += total
        book.auto += auto or ZERO
        used[binding] = total
    return used


async def _marks(db, uid, bindings, book, state=None):
    rows = {r.binding: r for r in await db.scalars(select(VenueSnapshot).where(
        VenueSnapshot.user_id == uid, VenueSnapshot.binding.in_(bindings),
    ).execution_options(populate_existing=True))}
    for binding, a in bindings.items():
        snapshot = venue_accounts.snapshot_view(a, rows.get(binding))
        book.mark(binding, snapshot, current=fresh(snapshot))
        if state and a.private_stream:
            from .venue_streams import live_status
            if live_status(state, a)["phase"] != "live":
                book.reasons.add("stale")
    return sorted((key, row.revision, row.synced_at or 0) for key, row in rows.items())


async def assess(db, state, uid, *, configured=None, dispatch=(), ignore_plan=None):
    bindings = members(venue_accounts.accounts(uid) if configured is None else configured)
    policy = await db.get(PortfolioPolicy, uid, populate_existing=True)
    cap = Limits.model_validate(policy.limits) if policy else None
    with localcontext() as ctx:
        ctx.prec = 110
        book = Portfolio(sum((a.max_daily for a in bindings.values()), ZERO), len(bindings), cap)
        if not bindings:
            book.reasons.add("no_accounts")
        if policy:
            book.peak = Decimal(policy.peak)
            if policy.members != sorted(bindings):
                book.reasons.add("membership")
            if policy.tripped:
                book.reasons.add("circuit")
        revisions = await _marks(db, uid, bindings, book, state)
        if await db.scalar(text("SELECT EXISTS(SELECT FROM exchange_work.recovery WHERE owner=:uid)"), {"uid": uid}):
            book.reasons.add("recovery")
        orders = await _commitments(db, uid, bindings, book, dispatch)
        now = access.now()
        used = await _daily(db, uid, book, now)
        query = select(Plan, Control).join(Control, (Plan.owner == Control.owner) & (Plan.binding == Control.binding))
        plans = await db.execute(query.where(Plan.owner == uid, Plan.status == "active", Plan.epoch == Control.epoch)
                                 .execution_options(populate_existing=True))
        grants = []
        for p, ctl in plans:
            if p.id != ignore_plan and p.binding in bindings and armed(state, bindings[p.binding], ctl):
                book.reserved[p.binding] += p.budget - p.used
                grants.append((str(p.grant_id), money(p.budget), money(p.used)))
        book.allocated = sum(book.reserved.values(), ZERO)
        scope = Admission(uid, now // 86400, {key: permit(state, a) for key, a in bindings.items()},
                          tuple(t for _, _, t in revisions))
        review = hashlib.sha256(json.dumps([
            str(uid), str(policy.revision) if policy else None, sorted(scope.permits.items()), revisions,
            scope.day, orders, sorted(grants), money(book.daily), money(book.auto),
        ]).encode()).hexdigest()
        return book, used, policy, review, scope


async def overview(db, state, uid, configured):
    book, _, policy, review, _ = await assess(db, state, uid, configured=configured)
    return dict(**book.public(), review_id=review, circuit=policy.tripped if policy else None,
                since=policy.since if policy else None, failures=max(policy.failures.values(), default=0) if policy else 0)


async def admit(db, state, account, *, new=ZERO, automatic=False, allocation=ZERO, ignore_plan=None, dispatch=()):
    book, used, _, _, scope = await assess(db, state, account.owner, dispatch=dispatch, ignore_plan=ignore_plan)
    failures = book.breach(new=new, automatic=automatic, allocation=allocation)
    reserved = book.reserved[account.binding] + allocation
    charge = max(new, reserved + (ZERO if automatic else new))
    if used.get(account.binding, ZERO) + charge > account.max_daily:
        raise VenueError("limit", risks=["daily", *failures])
    if failures:
        raise VenueError("risk", risks=failures)
    scope.verify(state)
    return scope


def _trip(db, policy, account, reason):
    if not policy.tripped:
        policy.tripped = reason
        policy.revision = uuid4()
        audit(db, account, "risk_" + reason, policy.revision)


async def observe(db, account, *, outcome: Literal["fault", "progress", "current"]):
    """A verified history prefix breaks the fault streak, but cannot value the portfolio."""
    policy = await db.get(PortfolioPolicy, account.owner, populate_existing=True)
    if not policy or account.binding not in policy.members:
        return
    counts = dict(policy.failures)
    if outcome == "fault":
        n = counts[account.binding] = min(FAULTS, counts.get(account.binding, 0) + 1)
        if n >= FAULTS:
            _trip(db, policy, account, "sync_faults")
    else:
        counts.pop(account.binding, None)
    if outcome == "current":
        bindings = members(venue_accounts.accounts(account.owner))
        if sorted(bindings) == policy.members:
            with localcontext() as ctx:
                ctx.prec = 110
                book = Portfolio(ZERO, len(bindings), Limits.model_validate(policy.limits), Decimal(policy.peak))
                await _marks(db, account.owner, bindings, book)
                if book.equity_ready:
                    policy.peak = money(max(book.peak, book.equity))
                    if book.drawdown >= Decimal(book.limits.max_drawdown_pct):
                        _trip(db, policy, account, "drawdown")
    policy.failures = counts


async def unresolved(db, account):
    policy = await db.get(PortfolioPolicy, account.owner, populate_existing=True)
    if policy and account.binding in policy.members:
        _trip(db, policy, account, "uncertain")


async def configure(db, state, uid, payload):
    configured = venue_accounts.accounts(uid)
    bindings = members(configured)
    book, _, policy, review, scope = await assess(db, state, uid, configured=configured)
    require(review == payload.review_id, "conflict")
    require(bindings and book.equity > 0 and not book.reasons - {"circuit", "membership"}, "risk")
    reset = payload.action == "reset"
    require(reset == (payload.limits is None), "invalid")
    changed = bool(policy and policy.members != sorted(bindings))
    if reset:
        require(policy and policy.tripped and not changed, "conflict")
        limits = policy.limits
    else:
        require(not policy or not policy.tripped or changed, "risk")
        limits = payload.limits.model_dump()
        require(Decimal(limits["max_daily"]) <= book.capacity, "limit")
    if not policy:
        policy = PortfolioPolicy(owner=uid)
        db.add(policy)
    if not policy.peak or changed or reset:
        policy.peak, policy.since = money(book.equity), access.now()
    policy.revision, policy.limits, policy.members = uuid4(), limits, sorted(bindings)
    policy.failures, policy.tripped = {}, None
    # Lowering the limit must latch an existing breach immediately, even
    # when the very next account sync would show a recovered balance.
    if not reset and not changed and book.drawdown >= Decimal(limits["max_drawdown_pct"]):
        _trip(db, policy, next(iter(bindings.values())), "drawdown")
    await revoke_authorizations(db, uid)
    scope.verify(state)
    for a in bindings.values():
        audit(db, a, "risk_reset" if reset else "risk_configure", policy.revision)
    await db.commit()
