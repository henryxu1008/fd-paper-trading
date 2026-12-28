"""Spot execution policies attached to the existing parent order.

No timers or child open orders. Each transition uses a committed venue frame
and is persisted by the same transaction as the wallet and its depth cursor.
"""

from decimal import Decimal
from uuid import UUID

from ..errors import APIError
from .catalogue import PAIRS, QUANTITY_STEP, TICK
from .matching import walk
from .models import Trade, Wallet
from .order_book import available_levels, depth_usage
from .rules import ZERO, number
from .tape import Frame

MAX_SLICES = 100


_REPLACEABLE = {"queued_at_sequence", "time_in_force", "original_quantity", "post_only", "queue", "queue_ahead"}


def replaceable(trade: Trade) -> bool:
    """Use the same eligibility for portfolio actions and locked execution."""
    plan = trade.plan or {}
    return (trade.status == "PENDING" and trade.product == "spot" and trade.limit_price is not None
            and plan.get("time_in_force", "GTC") == "GTC" and _REPLACEABLE.issuperset(plan))


def replacement(trades: list[Trade], intent: dict) -> tuple[Trade, dict]:
    """Rebuild an ordinary spot limit from the settled, locked remainder."""
    target = UUID(intent["id"])
    old = next((t for t in trades if t.id == target and t.status == "PENDING"), None)
    if old is None:
        raise APIError("order_changed", "Refresh the remaining order before editing", 409)
    plan = old.plan or {}
    if not replaceable(old):
        raise APIError("replace_unsupported", "Only ordinary resting spot limits can be edited", 409)
    if (old.quantity != Decimal(intent["expected_quantity"])
            or old.limit_price != Decimal(intent["expected_limit_price"])):
        raise APIError("order_changed", "Price or remaining quantity changed", 409)
    if old.quantity == Decimal(intent["quantity"]) and old.limit_price == Decimal(intent["limit_price"]):
        raise APIError("order_unchanged", "Change the limit or remaining quantity", 409)
    return old, dict(action="place", product="spot", symbol=old.symbol, side=old.side,
                     quantity=intent["quantity"], limit_price=intent["limit_price"], time_in_force="GTC",
                     post_only=bool(plan.get("post_only")), queue=bool(plan.get("queue")))


def _invalid():
    raise APIError("invalid_execution", "Check order policy, limit, disclosure size and time slices")


def _released(original: Decimal, slices: int, index: int) -> Decimal:
    # Round cumulative targets, so even the final odd lot is released exactly once.
    return ((original / QUANTITY_STEP) * index // slices) * QUANTITY_STEP


def _peers(orders, order):
    return (x for x in orders if x is not order and x.status == "PENDING" and x.symbol == order.symbol
            and x.side == order.side and x.limit_price == order.limit_price and (x.plan or {}).get("queue"))


def _ahead(orders, trade, frame, wallet):
    peer = next(_peers(orders, trade), None)
    if peer:
        # One simulated external queue per price. Internal FIFO is enforced separately.
        return peer.plan["queue_ahead"]
    asks = trade.side == "SELL"
    _, sizes = depth_usage(wallet, frame, asks)
    for price, remaining, _, _ in available_levels(frame, asks, sizes):
        if price == trade.limit_price:
            return number(remaining)
    return "0"


def configure(trade: Trade, intent: dict, frame: Frame, wallet: Wallet, orders: list[Trade], basis: Decimal):
    tif = intent.get("time_in_force")
    post, queue = intent.get("post_only"), intent.get("queue")
    display = intent.get("display_quantity")
    slices, interval = intent.get("twap_slices"), intent.get("twap_interval")
    timed = slices is not None or interval is not None
    if not (tif or post or queue or display is not None or timed):
        return
    if trade.product != "spot" or trade.plan:
        _invalid()
    tif = tif or "GTC"
    if (tif not in ("IOC", "FOK", "GTC") or (tif == "GTC" and not trade.limit_price)
            or (tif != "GTC" and (post or queue or display is not None or timed))
            or sum((bool(post or queue), display is not None, timed)) > 1):
        _invalid()
    total = trade.quantity
    plan = {"time_in_force": tif, "original_quantity": number(total)}
    if post:
        crosses = trade.limit_price >= frame.quote.ask if trade.side == "BUY" else trade.limit_price <= frame.quote.bid
        if crosses:
            raise APIError("post_only_cross", "A post-only limit cannot take liquidity", 409)
        plan["post_only"] = True
    if queue:
        plan.update(queue=True, queue_ahead=_ahead(orders, trade, frame, wallet))
    smallest = total
    if display is not None:
        smallest = Decimal(display)
        if not ZERO < smallest < total or total > smallest * MAX_SLICES:
            _invalid()
        plan.update(display_quantity=display, visible_quantity=display)
    if timed:
        if (slices is None or interval is None or not 2 <= slices <= MAX_SLICES
                or not TICK <= interval <= 3600):
            _invalid()
        smallest = _released(total, slices, 1)
        if not smallest:
            _invalid()
        plan.update(twap_slices=slices, twap_interval=interval, released_slices=1,
                    next_at=trade.created_at + interval, visible_quantity=number(smallest))
    if smallest != total and trade.side == "BUY" and basis * smallest / PAIRS[trade.symbol].quote_per_usdt < 1:
        raise APIError("minimum_order", "Each regular child order must be worth at least 1 virtual USDT")
    trade.plan = plan


def next_release(trade: Trade, now: int) -> int | None:
    """First open synthetic tick at or after the due time, including across weekends."""
    due = (trade.plan or {}).get("next_at")
    if due is None:
        return None
    return PAIRS[trade.symbol].open_tick(max(trade.checked_at + TICK, due), now)


def release(trade: Trade, ts: int):
    plan = trade.plan or {}
    due = plan.get("next_at")
    if due is None or ts < due:
        return
    n, index = plan["twap_slices"], plan["released_slices"] + 1
    total = Decimal(plan["original_quantity"])
    visible = _released(total, n, index) - (total - trade.quantity)
    if not Decimal(plan["visible_quantity"]):
        plan = {**plan, "priority_at": ts}
    # No catch-up burst across a market close or a hole in the recorded tape.
    trade.plan = {**plan, "visible_quantity": number(visible), "released_slices": index,
                  "next_at": ts + plan["twap_interval"] if index < n else None}


def consume_queue(wallet: Wallet, trade: Trade, orders: list[Trade], frame: Frame):
    """Use only eligible opposite depth for the simulated orders ahead, without wallet postings."""
    ahead = Decimal((trade.plan or {}).get("queue_ahead", "0"))
    if ahead <= 0:
        return
    matched = walk(wallet, frame, trade.side == "BUY", ahead, trade.limit_price).filled_quantity
    if matched:
        for peer in (trade, *_peers(orders, trade)):
            peer.plan = {**peer.plan, "queue_ahead": number(ahead - matched)}


def after_fill(trade: Trade, filled: Decimal, remaining: Decimal, ts: int, sequence: int):
    plan = trade.plan or {}
    if "visible_quantity" not in plan:
        return
    visible = Decimal(plan["visible_quantity"]) - filled
    if not visible and remaining and plan.get("display_quantity"):
        # Replenishment loses time priority and cannot execute again on this tick.
        visible = min(remaining, Decimal(plan["display_quantity"]))
        plan = {**plan, "priority_at": ts, "queued_at_sequence": sequence}
    trade.plan = {**plan, "visible_quantity": number(visible)}
