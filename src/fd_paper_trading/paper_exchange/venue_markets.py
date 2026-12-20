"""Validate spot trading rules from exchangeInfo / public instruments before presenting an order."""
import asyncio
from decimal import Decimal, localcontext

from .order_wire import _AMOUNT, _decode, require
from .venue_adapter import Adapter, okx_id
from .venue_http import request_json
from .venue_native import capabilities


async def read_markets(*requests):
    """Stop sibling requests on the first failure, including when a stream is retired."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(request) for request in requests]
    except ExceptionGroup as errors:
        # Preserve the typed protocol error used by the account and demo handlers.
        raise errors.exceptions[0] from None
    return [task.result() for task in tasks]


def _positive(value: str) -> str:
    require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0, "spec")
    return value


def spot_rules(item: dict, symbol: str, binance: bool, *, adapter=None) -> dict | None:
    require(isinstance(item, dict), "spec")
    if binance:
        require(item.get("symbol") == symbol and item.get("quoteAsset") == "USDT"
                and item.get("baseAsset") == symbol[:-4], "spec")
        if (item.get("status") != "TRADING" or item.get("isSpotTradingAllowed") is not True
                or not isinstance(item.get("orderTypes"), list) or "LIMIT" not in item["orderTypes"]):
            return None
        rows = item.get("filters")
        require(isinstance(rows, list) and all(isinstance(f, dict) and isinstance(f.get("filterType"), str)
                                               for f in rows), "spec")
        filters = {f["filterType"]: f for f in rows}
        require(len(rows) == len(filters), "spec")
        lot = filters.get("LOT_SIZE", {})
        tick = filters.get("PRICE_FILTER", {}).get("tickSize")
        step, minimum = lot.get("stepSize"), lot.get("minQty")
        limit = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL", {})
        notional = _positive(limit.get("minNotional"))
    else:
        require(item.get("instId") == okx_id(symbol) and item.get("instType") == "SPOT"
                and item.get("baseCcy") == symbol[:-4] and item.get("quoteCcy") == "USDT", "spec")
        if item.get("state") != "live":
            return None
        tick, step, minimum = item.get("tickSz"), item.get("lotSz"), item.get("minSz")
        notional = "0"
    rules = dict(symbol=symbol, tick=_positive(tick), step=_positive(step), minimum=_positive(minimum),
                 min_notional=notional)
    if features := capabilities(adapter, item):
        rules["native"] = features
    return rules


def swap_rules(item: dict, symbol: str) -> tuple[str, dict | None]:
    """A suspended contract may still have open positions requiring valuation."""
    require(isinstance(item, dict) and item.get("instId") == okx_id(symbol) + "-SWAP"
            and item.get("instType") == "SWAP" and item.get("ctType") == "linear"
            and item.get("settleCcy") == "USDT" and item.get("ctValCcy") == symbol[:-4]
            and Decimal(_positive(item.get("ctMult") or "1")) == 1, "spec")
    size = _positive(item.get("ctVal"))
    if item.get("state") != "live":
        return size, None
    return size, dict(symbol=symbol, tick=_positive(item.get("tickSz")), step=_positive(item.get("lotSz")),
                      minimum=_positive(item.get("minSz")), min_notional="0", contract_size=size)


async def current_rules(adapter: Adapter, symbol: str, product="spot"):
    """Read the exact instrument again without transmitting any credentials."""
    require(adapter.supports(product, symbol), "unsupported")
    binance = adapter.venue == "binance"
    inst = okx_id(symbol) + ("-SWAP" if product == "swap" else "")
    fields = {"symbol": symbol} if binance else {"instType": product.upper(), "instId": inst}
    status, data = await request_json(adapter, {}, "instruments", fields)
    item = _decode(data, status, "instruments", binance)
    if binance:
        rows = item.get("symbols")
        require(isinstance(rows, list) and len(rows) == 1, "spec")
        item = rows[0]
    if product == "spot":
        return spot_rules(item, symbol, binance, adapter=adapter)
    _, rules = swap_rules(item, symbol)
    return rules


def accepts(rules: dict, quantity: str, price: str) -> bool:
    with localcontext() as ctx:
        ctx.prec = 80
        q, p = Decimal(_positive(quantity)), Decimal(_positive(price))
        return (q >= Decimal(rules["minimum"]) and q % Decimal(rules["step"]) == 0
                and p % Decimal(rules["tick"]) == 0 and p * q >= Decimal(rules["min_notional"]))
