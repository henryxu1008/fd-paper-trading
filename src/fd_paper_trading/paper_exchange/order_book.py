"""Account-local price/time priority and sparse, read-only book projections."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from ..errors import APIError
from .catalogue import PAIRS
from .ledger_facts import ZERO, number
from .models import Trade, Wallet
from .tape import SYNTHETIC, Frame


def visible(trade: Trade) -> Decimal:
    plan = trade.plan or {}
    return Decimal(plan["visible_quantity"]) if "visible_quantity" in plan else trade.quantity


def priority(trade: Trade, ts: int, reason: str):
    """Protect exits and market orders. All entries taking a side share one queue."""
    plan = trade.plan or {}
    sequence = plan.get("queued_at_sequence", 0)
    if trade.status != "PENDING" or not trade.limit_price or reason == "OCO_STOP":
        # A perpetual position can still carry its original entry limit.
        return 0, ZERO, trade.created_at, sequence
    buy = trade.side in ("BUY", "LONG")
    at = plan.get("priority_at", trade.created_at)
    if reason == "TRIGGER" or (plan.get("twap_slices") and not visible(trade)):
        # First activation of a stop limit or release after an empty TWAP tip.
        at = ts
    elif plan.get("triggered_at") and not plan.get("oco_limit"):
        at = plan["triggered_at"]
    # Legacy orders without a sequence fall back to the durable order id,
    # independent of query order or how many replay windows were processed.
    return (2 if buy else 1), (-trade.limit_price if buy else trade.limit_price), at, sequence, trade.id.int


def _depth_time(symbol, usage, source):
    at = usage.get("at")
    if at is not None and source == SYNTHETIC.name and not PAIRS[symbol].is_open(at):
        # Normalize legacy weekend cursors written with publication time.
        return PAIRS[symbol].last_tick(at)
    return at


@lru_cache(maxsize=4096)
def _price(raw: str) -> Decimal:
    return Decimal(raw)


@lru_cache(maxsize=4096)
def _level(raw: str, size: str):
    # Only cache immutable, public L2 values. Never share usage or fills.
    try:
        price, quantity = _price(raw), Decimal(size)
    except InvalidOperation:
        raise APIError("invalid_depth", "Invalid number in the order book", 409) from None
    if not price.is_finite() or price <= ZERO or not quantity.is_finite() or quantity < ZERO:
        raise APIError("invalid_depth", "Invalid price or size in the order book", 409)
    return price, quantity


def _sizes(usage) -> dict[Decimal, tuple[str, str]]:
    # Compare by numeric tick, but persist the provider's spelling so that
    # an adjacent release can still read every debit after a rollback.
    sizes = {}
    for raw, quantity in usage["sizes"].items():
        price = _price(raw)
        if price in sizes:
            quantity = number(Decimal(sizes[price][1]) + Decimal(quantity))
        sizes[price] = raw, quantity
    return sizes


def available_levels(frame: Frame, buy: bool, consumed: dict[Decimal, tuple[str, str]] | None):
    """Read each L2 level once, in execution order, without mutating the tape."""
    if consumed is None:
        return
    previous = None
    for level in frame.book["asks" if buy else "bids"]:
        raw = str(level["price"])
        price, quantity = _level(raw, str(level["quantity"]))
        if previous is not None and (price <= previous if buy else price >= previous):
            raise APIError("invalid_depth", "Invalid price or size in the order book", 409)
        previous = price
        used = Decimal(consumed[price][1]) if price in consumed else ZERO
        if quantity > used:
            yield price, quantity - used, raw, used


def depth_usage(wallet: Wallet, frame: Frame, buy: bool):
    symbol = frame.quote.instrument_id
    key = symbol + (":ask" if buy else ":bid")
    usage = (wallet.liquidity or {}).get(key, {})
    at = _depth_time(symbol, usage, frame.source)
    if at is not None and at > frame.depth_at:
        # A lagging reader cannot rewind the committed cursor and restore
        # the previously consumed depth of either publication.
        return key, None
    return key, _sizes(usage) if at == frame.depth_at else {}


def _resting(trade):
    if trade.status != "PENDING" or not trade.limit_price:
        return False
    plan = trade.plan or {}
    if plan.get("stop_price") and not (plan.get("triggered_at") or plan.get("oco_limit")):
        return False
    return visible(trade) > ZERO


def project(book, now: int, source: str) -> dict:
    """Only own visible tips and debits. Never regenerate, copy or mutate market L2."""
    if not book.trades and not book.wallet.liquidity:
        return {}
    result = {}
    ahead = defaultdict(Decimal)
    for trade in sorted(filter(_resting, book.trades), key=lambda t: priority(t, now, "MATCH")):
        size = visible(trade)
        key = trade.symbol, trade.side in ("BUY", "LONG")
        result.setdefault(trade.symbol, {}).setdefault("queue", []).append({
            "id": str(trade.id), "side": trade.side, "price": number(trade.limit_price),
            "visible": number(size), "ahead": number(ahead[key]),
            "external": (trade.plan or {}).get("queue_ahead", "0"),
        })
        ahead[key] += size
    for key, usage in (book.wallet.liquidity or {}).items():
        symbol, side = key.split(":")
        at = _depth_time(symbol, usage, source)
        frame = book.frames.get(symbol)
        if frame is not None:
            if at != frame.depth_at:
                continue
        elif source == SYNTHETIC.name and at != PAIRS[symbol].last_tick(now):
            continue
        # A final sale may leave no open position and thus no captured frame.
        # Clients also check the exact publication before applying the debit.
        sizes = {number(px.normalize()): size for px, (_, size) in _sizes(usage).items()}
        result.setdefault(symbol, {})[side + "s"] = {"at": at, "sizes": sizes}
    return result
