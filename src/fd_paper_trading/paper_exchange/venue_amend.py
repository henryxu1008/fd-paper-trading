"""Crash-safe amendments to a single manual, ordinary spot limit."""
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import access, venue_native, venue_risk
from .execution import TERMINAL, merge_receipt
from .venue_client_transport import require
from .venue_control import Control, VenueOrder, armed, guard_identity, ready, require_fresh_stream, verify
from .venue_native_wire import LimitReport


class Amendment(ExchangeBase):
    __tablename__ = "exchange_venue_amendments"
    __table_args__ = (Index("ix_venue_amendment_history", "owner", "target", "revision"),)

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    target: Mapped[UUID]
    revision: Mapped[int] = mapped_column(BigInteger)
    previous: Mapped[dict] = mapped_column(JSONB)
    proposed: Mapped[dict] = mapped_column(JSONB)
    at: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    resolved_at: Mapped[int | None] = mapped_column(BigInteger)

    def public(self):
        return dict(request_id=self.request_id, previous=self.previous, proposed=self.proposed, at=self.at,
                    status=self.status, resolved_at=self.resolved_at)


def pending(order):
    return (order.routing or {}).get("pending")


def candidate(order, params):
    return dict(order.fields, price=params["price"], quantity=params["quantity"])


def _check(order, account, revision, params, snapshot):
    from .venue_orders import amount, instrument, valuation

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
    from .venue_orders import relock, same_terms, transmit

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


async def send(client, order):
    update = pending(order)
    return await client.amend(order.client_id, order.venue_order_id, UUID(update["request_id"]).hex,
                              candidate(order, update), order.fields)


async def _attempt(db, order):
    update = pending(order)
    require(update, "conflict")
    attempt = await db.get(Amendment, (order.owner, UUID(update["request_id"])), with_for_update=True)
    require(attempt and attempt.status == "pending" and attempt.target == order.request_id, "conflict")
    return attempt


async def not_sent(db, order):
    """Resolve only a local refusal. A failed read after a write must remain pending."""
    attempt = await _attempt(db, order)
    attempt.status, attempt.resolved_at = "not_sent", access.now()
    order.routing = {key: value for key, value in order.routing.items() if key != "pending"} or None


async def settle(db, order, reply: LimitReport):
    """Only an observed effective size or a terminal original can resolve an ambiguous amendment."""
    route = dict(order.routing)
    attempt = await _attempt(db, order)
    require(isinstance(reply, LimitReport), "unconfirmed")

    def matches(terms):
        return Decimal(reply.price) == Decimal(terms["price"]) and Decimal(reply.quantity) == Decimal(terms["quantity"])

    applied = matches(attempt.proposed)
    require(applied or matches(attempt.previous), "unconfirmed")
    # Validate the fill and original native ID before changing either the
    # effective terms or the amendment journal.
    merge_receipt(order, reply.order, reply.quantity)
    if not applied and order.status not in TERMINAL:
        order.status = "unknown"
        return
    if applied:
        route.setdefault("original", order.fields)
        order.fields = candidate(order, attempt.proposed)
        route["amended"] = True
    del route["pending"]
    order.routing = route or None
    attempt.status = "confirmed" if applied else "superseded"
    attempt.resolved_at = access.now()
