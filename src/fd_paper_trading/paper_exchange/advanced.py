"""Spot execution policies attached to the existing parent order.

No timers or child open orders. Each transition uses a committed venue frame
and is persisted by the same transaction as the wallet and its depth cursor.
"""

from decimal import Decimal

from ..api.errors import APIError
from .catalogue import DAY, PAIRS, QUANTITY_STEP, TICK
from .matching import walk
from .models import Trade, Wallet
from .rules import ZERO, number
from .tape import Frame

MAX_SLICES = 100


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
    side = "bid" if trade.side == "BUY" else "ask"
    used = (wallet.liquidity or {}).get(f"{trade.symbol}:{side}", {})
    for level in frame.book[side + "s"]:
        if Decimal(level["price"]) == trade.limit_price:
            consumed = used["sizes"].get(level["price"], "0") if used.get("at") == frame.at else "0"
            return number(max(ZERO, Decimal(str(level["quantity"])) - Decimal(consumed)))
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
    due = max(trade.checked_at + TICK, due + (-due % TICK))
    while due <= now and not PAIRS[trade.symbol].is_open(due):
        due = (due // DAY + 1) * DAY
    return due if due <= now else None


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


def priority(trade: Trade, ts: int, reason: str):
    """Protect risk events, then rank resting spot limits by side, price and FIFO."""
    plan = trade.plan or {}
    group, price = 0, ZERO
    at = plan.get("priority_at", trade.created_at)
    if trade.product == "spot" and trade.limit_price and reason != "OCO_STOP":
        group = 1 if trade.side == "SELL" else 2
        price = trade.limit_price if trade.side == "SELL" else -trade.limit_price
        # Enqueue a new TWAP tip when it becomes visible, not at the time
        # its parent was created. Persist the same time in release().
        if plan.get("twap_slices") and not Decimal(plan["visible_quantity"]):
            at = ts
    return group, price, at, plan.get("queued_at_sequence", 0)
