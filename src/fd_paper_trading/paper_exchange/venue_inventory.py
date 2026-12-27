"""Attribute spot inventory to grants using reconciled fills, including base-currency fees."""
from collections import defaultdict
from decimal import Decimal, localcontext

from sqlalchemy import select

from .order_receipts import TERMINAL
from .venue_errors import VenueError
from .venue_models import Plan, VenueOrder, scoped
from .venue_snapshots import VenueEvent


async def inventory(db, account, snapshot, symbol, *, selling=None, quantity=0, exclude=None):
    """Return the unallocated baseline for new plans, or validate a proposed sale."""
    asset = symbol.removesuffix("USDT")
    balance = next((b for b in snapshot["balances"] if b["asset"] == asset), None)
    total = Decimal(balance["total"]) if balance else Decimal(0)
    free = Decimal(balance["free"]) if balance else Decimal(0)
    plans = list(await db.scalars(scoped(Plan, account).where(
        Plan.symbol == symbol, Plan.status != "exited",
    )))
    if not plans and selling is None:
        return total
    orders = scoped(VenueOrder, account).where(
        VenueOrder.plan_id.in_([p.id for p in plans]), VenueOrder.status != "rejected",
    )
    if exclude is not None:
        # Only the current, as yet untransmitted intent has no remote identity.
        orders = orders.where(VenueOrder.request_id != exclude)
    by_order = defaultdict(list)
    data = VenueEvent.data
    for fill in await db.scalars(select(data).where(
        VenueEvent.user_id == account.owner, VenueEvent.binding == account.binding,
        data["kind"].astext == "fill", data["symbol"].astext == symbol, data["product"].astext == "spot",
        data["order_id"].astext.in_(orders.with_only_columns(VenueOrder.venue_order_id)),
    )):
        by_order[fill.get("order_id")].append(fill)

    held, pending = defaultdict(Decimal), defaultdict(Decimal)
    seen = set()
    with localcontext() as ctx:
        ctx.prec = 76
        for order in await db.scalars(orders):
            oid, pid = order.venue_order_id, order.plan_id
            if not oid or oid in seen:
                raise VenueError("unconfirmed")
            seen.add(oid)
            confirmed = Decimal(order.filled or "0")
            matched = Decimal(0)
            for fill in by_order[oid]:
                if (fill["side"] != order.fields["side"] or not fill["quantity"]
                        or fill.get("fee") is None or not fill.get("fee_asset")):
                    raise VenueError("unconfirmed")
                matched += Decimal(fill["quantity"])
                if fill["fee_asset"].upper() == asset:
                    held[pid] += min(Decimal(0), Decimal(fill["fee"]))
            if matched != confirmed:
                raise VenueError("unconfirmed")
            if order.fields["side"] == "BUY":
                held[pid] += confirmed
            else:
                held[pid] -= confirmed
                if order.status not in TERMINAL:
                    pending[pid] += Decimal(order.fields["quantity"]) - confirmed

        # Preserve the pre-existing account balance and other plans' holdings,
        # even when a manual trade or transfer occurred outside this application.
        baseline = total - sum(held.values())
        if any(p.inventory_floor is None or baseline < p.inventory_floor or held[p.id] < pending[p.id]
               for p in plans):
            raise VenueError("unconfirmed")
        if selling is not None and quantity > min(free, held[selling] - pending[selling]):
            raise VenueError("limit")
        return baseline
