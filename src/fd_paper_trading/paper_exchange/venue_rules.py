"""Offline validation of venue instruments, native capabilities and order increments."""
from decimal import Decimal, localcontext
from typing import Literal

from .order_wire import _AMOUNT, require
from .venue_adapter import Site, okx_id

Feature = Literal["take_profit", "stop_loss", "trigger", "oco", "amend_quantity", "amend_price"]


def capabilities(adapter, instrument):
    if not adapter or adapter.demo or adapter.site != Site.GLOBAL:
        return []
    if adapter.venue == "okx":
        # The caller separately checks the account supports cash trading
        # without automatic borrowing. No attached or market-price orders.
        return ["take_profit", "stop_loss", "trigger", "oco", "amend_quantity", "amend_price"]
    if adapter.venue != "binance":
        return []
    types = instrument["orderTypes"]
    result = []
    if "TAKE_PROFIT_LIMIT" in types:
        result.append("take_profit")
    if "STOP_LOSS_LIMIT" in types:
        result.append("stop_loss")
    if len(result) == 2:
        result.append("trigger")
        if instrument.get("ocoAllowed") is True:
            result.append("oco")
    if instrument.get("amendAllowed") is True:
        result.append("amend_quantity")
    return result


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


def accepts(rules: dict, quantity: str, price: str) -> bool:
    with localcontext() as ctx:
        ctx.prec = 80
        q, p = Decimal(_positive(quantity)), Decimal(_positive(price))
        return (q >= Decimal(rules["minimum"]) and q % Decimal(rules["step"]) == 0
                and p % Decimal(rules["tick"]) == 0 and p * q >= Decimal(rules["min_notional"]))
