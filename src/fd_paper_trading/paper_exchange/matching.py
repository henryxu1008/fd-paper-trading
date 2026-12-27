"""SimFillEngine price eligibility with finite, wallet-local depth and exact lot sizes."""

from decimal import Decimal

from ..execution.fill_engine import FillResult, SimFillEngine
from ..execution.positions import apply_average_fill
from ..marketdata.provider import Quote
from .catalogue import PAIRS, QUANTITY_STEP, Pair
from .models import CopyPlan, Holding, Wallet
from .rules import ZERO, cash, number, spot_amount
from .tape import SYNTHETIC, Frame

ENGINE = SimFillEngine()
PRICE_STEP = Decimal("0.000000000001")

# Shared ledger event categories for execution notices and realized results.
COPY_FILLS = ("COPY_BUY", "COPY_SELL")
ORDER_FILLS = ("BUY", "SELL", "OPEN", "PREMIUM", *COPY_FILLS)
FILLS = {
    *ORDER_FILLS, "CLOSED", "PARTIAL_CLOSE", "TAKE_PROFIT", "STOP_LOSS", "TRAILING", "EXPIRED", "LIQUIDATED",
}


def depth_usage(wallet: Wallet, frame: Frame, buy: bool):
    """Read one side's consumed levels for matching and simulated queue priority."""
    symbol = frame.quote.instrument_id
    key = symbol + (":ask" if buy else ":bid")
    usage = (wallet.liquidity or {}).get(key, {})
    at = usage.get("at")
    if at is not None and frame.source == SYNTHETIC.name and not PAIRS[symbol].is_open(at):
        # Normalize legacy weekend cursors written with publication time.
        at = PAIRS[symbol].last_tick(at)
    return key, dict(usage["sizes"]) if at == frame.depth_at else {}


def quote_depth(wallet: Wallet, frame: Frame, buy: bool, size: Decimal, limit: Decimal | None = None):
    """Stage a depth change. Rejecting a fill never requires reversing consumption."""
    key, consumed = depth_usage(wallet, frame, buy)
    fills = []
    amount = cost = ZERO
    for level in frame.book["asks" if buy else "bids"]:
        price = Decimal(level["price"])
        used = Decimal(consumed.get(level["price"], "0"))
        available = Decimal(str(level["quantity"])) - used
        if available <= 0:
            continue
        quote = Quote(frame.quote.instrument_id, price, price, frame.at)
        fill = ENGINE.compute_fill(quote, "BUY" if buy else "SELL", "LIMIT" if limit else "MARKET",
                                   min(available, size - amount), limit)
        if fill.status != "FILLED":
            break
        fills.extend(fill.fills)
        amount += fill.filled_quantity
        cost += price * fill.filled_quantity
        consumed[level["price"]] = number(used + fill.filled_quantity)
        if amount == size:
            break
    if not amount:
        return FillResult("OPEN", [], ZERO, None), wallet.liquidity
    liquidity = {**(wallet.liquidity or {}), key: {"at": frame.depth_at, "sizes": consumed}}
    avg = (cost / amount).quantize(PRICE_STEP)
    return FillResult("FILLED" if amount == size else "PARTIALLY_FILLED", fills, amount, avg), liquidity


def walk(wallet: Wallet, frame: Frame, buy: bool, size: Decimal, limit: Decimal | None = None) -> FillResult:
    result, wallet.liquidity = quote_depth(wallet, frame, buy, size, limit)
    return result


def arrival(frame: Frame, side: str) -> dict:
    """Freeze the displayed same-side execution benchmark before any limit or trigger."""
    price = frame.quote.ask if side in ("BUY", "LONG") else frame.quote.bid
    return dict(arrival_price=number(price), arrival_at=frame.at)


def fill_facts(result: FillResult) -> dict:
    return {"fills": [{"price": number(p), "quantity": number(q)} for p, q in result.fills],
            "quantity": number(result.filled_quantity), "price": number(result.avg_fill_price)}


def template_buy(wallet: Wallet, frame: Frame, target: Decimal, budget: Decimal):
    """Both real practice fills and isolated shadows require an affordable complete lot."""
    if budget < 1 or target * frame.quote.ask < 1:
        return None, "TOO_SMALL"
    result, depth = quote_depth(wallet, frame, True, target)
    if result.filled_quantity != target:
        return None, "NO_DEPTH"
    if spot_amount(sum(px * qty for px, qty in result.fills), True)[0] > budget:
        return None, "TOO_SMALL"
    wallet.liquidity = depth
    return result, None


def buy_size(wallet: Wallet, frame: Frame, budget: Decimal) -> Decimal:
    """Largest affordable USDT spot lot including fees, using a non-consuming depth probe."""
    if budget <= 0:
        return ZERO
    size = (budget / frame.quote.ask).quantize(QUANTITY_STEP, rounding="ROUND_DOWN")
    if not size:
        return ZERO
    probe, _ = quote_depth(wallet, frame, True, size)
    total = gross = ZERO
    for price, qty in probe.fills:
        if spot_amount(gross + price * qty, True)[0] > budget:
            low, high = 0, int(qty / QUANTITY_STEP)
            while low + 1 < high:
                mid = (low + high) // 2
                if spot_amount(gross + price * QUANTITY_STEP * mid, True)[0] <= budget:
                    low = mid
                else:
                    high = mid
            return total + low * QUANTITY_STEP
        total += qty
        gross += price * qty
    return total


def settle_spot(holding: Holding | CopyPlan, pair: Pair, side: str, facts: dict):
    """One cost-basis calculation for manual holdings and isolated copy inventory."""
    size = Decimal(facts["quantity"])
    gross = sum(Decimal(f["price"]) * Decimal(f["quantity"]) for f in facts["fills"])
    buy = side == "BUY"
    net, fee = spot_amount(gross / pair.quote_per_usdt, buy)
    realized = ZERO
    if buy:
        holding.cost_basis += net
    else:
        basis = holding.cost_basis if size == holding.quantity else cash(holding.cost_basis * size / holding.quantity)
        holding.cost_basis -= basis
        realized = net - basis
    effective = net * pair.quote_per_usdt / size
    apply_average_fill(holding, side, size, effective, realized)
    if holding.quantity:
        holding.avg_price = holding.cost_basis * pair.quote_per_usdt / holding.quantity
    return -net if buy else net, fee, realized
