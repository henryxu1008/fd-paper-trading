"""Fetch venue instruments without credentials, then validate their rules offline."""
import asyncio

from .order_wire import _decode, require
from .venue_adapter import Adapter, okx_id
from .venue_http import request_json
from .venue_rules import accepts, spot_rules, swap_rules

__all__ = ["accepts", "current_rules", "read_markets", "spot_rules", "swap_rules"]


async def read_markets(*requests):
    """Stop sibling requests on the first failure, including when a stream is retired."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(request) for request in requests]
    except ExceptionGroup as errors:
        # Preserve the typed protocol error used by the account and demo handlers.
        raise errors.exceptions[0] from None
    return [task.result() for task in tasks]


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
