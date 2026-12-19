"""SimFillEngine price eligibility with finite, wallet-local depth and exact lot sizes."""

from decimal import Decimal

from ..execution.fill_engine import FillResult, SimFillEngine
from ..marketdata.provider import Quote
from .models import Wallet
from .rules import ZERO, number
from .tape import Frame

ENGINE = SimFillEngine()
PRICE_STEP = Decimal("0.000000000001")


def walk(wallet: Wallet, frame: Frame, buy: bool, size: Decimal, limit: Decimal | None = None) -> FillResult:
    key = frame.quote.instrument_id + (":ask" if buy else ":bid")
    usage = (wallet.liquidity or {}).get(key, {})
    consumed = {**usage["sizes"]} if usage.get("at") == frame.at else {}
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
        return FillResult("OPEN", [], ZERO, None)
    wallet.liquidity = {**(wallet.liquidity or {}), key: {"at": frame.at, "sizes": consumed}}
    avg = (cost / amount).quantize(PRICE_STEP)
    return FillResult("FILLED" if amount == size else "PARTIALLY_FILLED", fills, amount, avg)


def fill_facts(result: FillResult) -> dict:
    return {"fills": [{"price": number(p), "quantity": number(q)} for p, q in result.fills],
            "quantity": number(result.filled_quantity), "price": number(result.avg_fill_price)}
