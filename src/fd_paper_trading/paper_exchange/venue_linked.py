"""Atomic order-list transitions. One durable intent per native leg and one network instruction."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid5

from .execution import TERMINAL, merge_receipt
from .venue_amend import Amendment
from .venue_client_transport import require
from .venue_control import VenueOrder
from .venue_native import stop_cid
from .venue_native_wire import NativeReport


async def attach(db, account, order):
    fields = order.fields
    if account.venue != "binance" or fields.get("native", {}).get("kind") != "oco":
        return None
    other = uuid5(order.request_id, "oco-stop")
    require(not await db.get(VenueOrder, (account.owner, other))
            and not await db.get(Amendment, (account.owner, other)), "conflict")
    # Both rows share a single budget reservation. The maximum of the
    # mutually exclusive limits is carried by the primary row.
    order.routing = dict(peer=str(other), member="take_profit")
    peer = VenueOrder(
        owner=account.owner, binding=account.binding, request_id=other, client_id=stop_cid(order.client_id),
        routing=dict(peer=str(order.request_id), member="stop_loss"),
        fields=dict(fields, price=fields["native"]["stop_price"]), created_at=order.created_at,
        notional=Decimal(0), status="submitting",
    )
    db.add(peer)
    return peer


async def outstanding(db, query):
    """Plan one lookup or cancel per OCO, even when only the stop leg is still active."""
    rows = await db.execute(query.where(VenueOrder.status.not_in(TERMINAL)).with_only_columns(
        VenueOrder.request_id, VenueOrder.plan_id, VenueOrder.status, VenueOrder.routing["peer"].astext,
    ))
    seen, work = set(), []
    for rid, pid, status, peer in rows:
        if peer:
            pair = frozenset((str(rid), peer))
            if pair in seen:
                continue
            seen.add(pair)
        work.append((rid, pid, status))
    return work


async def group(db, order):
    route = order.routing or {}
    if not route.get("peer"):
        return order, None
    peer = await db.get(VenueOrder, (order.owner, UUID(route["peer"])), with_for_update=True, populate_existing=True)
    require(peer and peer.binding == order.binding and peer.routing
            and peer.routing.get("peer") == str(order.request_id)
            and peer.routing.get("group_id") == route.get("group_id")
            and {route["member"], peer.routing["member"]} == {"take_profit", "stop_loss"}, "conflict")
    return (order, peer) if route["member"] == "take_profit" else (peer, order)


async def manage(client, operation, order, peer):
    route = order.routing or {}
    original = route.get("original", order.fields)
    return await client.manage_native(
        operation, order.client_id, dict(original, created_at=order.created_at),
        oid=order.venue_order_id, group=route.get("group_id"),
        peer=peer.venue_order_id if peer else None, member=route.get("member"),
    )


def merge(rows, reply):
    """Validate every leg on copies before changing a single mapped row."""
    require(isinstance(reply, NativeReport), "unconfirmed")
    require((reply.state is None and len(reply.orders) == len(rows)) or (
        not reply.orders and reply.state in ("open", "canceled", "rejected", "cancel_pending")
    ), "unconfirmed")
    if len(rows) > 1:
        require(reply.group_id and (reply.orders or reply.state == "cancel_pending"), "unconfirmed")
        if reply.orders:
            require(len({item.venue_order_id for item in reply.orders}) == 2
                    and sum(bool(Decimal(item.filled or "0")) for item in reply.orders) <= 1, "unconfirmed")
    verified = []
    for index, order in enumerate(rows):
        route, fields = dict(order.routing or {}), order.fields
        if route.get("group_id"):
            require(route["group_id"] == reply.group_id, "unconfirmed")
        if reply.group_id:
            route["group_id"] = reply.group_id
        observed = SimpleNamespace(status=order.status, venue_order_id=order.venue_order_id, filled=order.filled)
        if reply.member:
            require(len(rows) == 1 and fields["native"]["kind"] == "oco"
                    and reply.member in ("stop_loss", "take_profit")
                    and route.get("member", reply.member) == reply.member, "unconfirmed")
            route["member"] = reply.member
            if reply.member == "stop_loss":
                route.setdefault("original", fields)
                fields = dict(fields, price=fields["native"]["stop_price"])
        if reply.orders:
            merge_receipt(observed, reply.orders[index], fields["quantity"])
        elif reply.state == "cancel_pending":
            if order.status not in TERMINAL:
                observed.status = "cancel_pending"
        else:
            # An untriggered OKX algo has no fill-bearing order number.
            require(reply.group_id and not order.venue_order_id and order.status not in TERMINAL, "unconfirmed")
            observed.status, observed.filled = reply.state, "0"
        verified.append((order, observed, route, fields))
    for order, observed, route, fields in verified:
        order.routing, order.fields = route or None, fields
        order.status, order.venue_order_id, order.filled = observed.status, observed.venue_order_id, observed.filled
