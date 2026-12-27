"""Native spot capabilities and price geometry shared by admission and preflight."""
from decimal import Decimal, localcontext
from uuid import UUID, uuid5

from .venue_errors import require
from .venue_rules import Feature, accepts, capabilities

# Binance lists start at zero. The negative sentinel identifies an unlinked order.
LIST_ID_PATTERN = r"^(?:0|[1-9][0-9]{0,31})$"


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
