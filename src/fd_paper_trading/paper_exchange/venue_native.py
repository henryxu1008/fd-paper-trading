"""Native spot capabilities and price geometry shared by admission and preflight."""
from decimal import Decimal, localcontext
from typing import Literal
from uuid import UUID, uuid5

from .venue_adapter import Site
from .venue_client_transport import require

Feature = Literal["take_profit", "stop_loss", "trigger", "oco", "amend_quantity", "amend_price"]

# Binance lists start at zero. The negative sentinel identifies an unlinked order.
LIST_ID_PATTERN = r"^(?:0|[1-9][0-9]{0,31})$"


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


def feature(spec, name):
    require(name in spec.get("native", ()), "unsupported")


def above(side, kind):
    return (side == "SELL") == (kind == "take_profit")


def trigger_type(fields):
    native = fields["native"]
    kind = native["kind"]
    if kind == "trigger":
        profit = (native["direction"] == "above") == above(fields["side"], "take_profit")
        kind = "take_profit" if profit else "stop_loss"
    return "STOP_LOSS_LIMIT" if kind == "stop_loss" else "TAKE_PROFIT_LIMIT"


def validate(fields, spec):
    """Validate both OCO legs independently, reserving only the highest possible limit."""
    from .venue_markets import accepts

    with localcontext() as ctx:
        ctx.prec = 80
        native, side = fields["native"], fields["side"]
        kind = native["kind"]
        require(fields["product"] == "spot" and fields["margin_mode"] == "cash"
                and not fields["reduce_only"] and side in ("BUY", "SELL"), "unsupported")
        feature(spec, kind)
        qty, price = fields["quantity"], fields["price"]
        mark = Decimal(spec.get("mark_price") or "0")
        require(mark > 0, "stale")
        tick = Decimal(spec["tick"])

        def leg(trigger, limit, higher):
            trigger, value = Decimal(trigger), Decimal(limit)
            require(trigger > 0 and value > 0 and trigger % tick == 0 and accepts(spec, qty, limit), "invalid")
            require(trigger > mark if higher else trigger < mark, "invalid")
            require(max(abs(trigger - mark), abs(value - mark)) <= mark * Decimal("0.05"), "limit")
            return value

        higher = (native["direction"] == "above" if kind == "trigger" else
                  above(side, "take_profit" if kind == "oco" else kind))
        value = leg(native["trigger"], price, higher)
        if kind == "oco":
            require(value > mark if higher else value < mark, "invalid")
            alternate = leg(native["stop_trigger"], native["stop_price"], not higher)
            require(alternate < mark if higher else alternate > mark, "invalid")
            value = max(value, alternate)
        return value


def list_cid(cid):
    return uuid5(UUID(cid), "oco-list").hex


def stop_cid(cid):
    return uuid5(UUID(cid), "oco-stop").hex
