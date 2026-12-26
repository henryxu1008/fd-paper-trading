"""Canonical order sizing and instrument checks shared by manual and automatic execution."""
from decimal import Decimal, InvalidOperation, ROUND_UP

from . import venue_native
from .venue_client_transport import VenueError, require


def amount(value):
    try:
        n = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise VenueError("invalid") from None
    require(n.is_finite() and n > 0 and -18 <= n.adjusted() <= 18, "invalid")
    return n


def instrument(snapshot, fields):
    for item in snapshot.get("instruments", []):
        if all(item.get(k) == fields[k] for k in ("symbol", "product", "margin_mode", "position_mode")):
            require(amount(fields["leverage"]) == amount(item["leverage"]), "stale")
            return item
    raise VenueError("unsupported")


def same_terms(current, rules):
    require(rules and rules["symbol"] == current["symbol"], "conflict")
    for field in ("tick", "step", "minimum", "min_notional", "contract_size"):
        default = "1" if field == "contract_size" else "0"
        require(Decimal(current.get(field) or default) == Decimal(rules.get(field, default)), "conflict")


def valuation(a, fields, snapshot):
    """Size contracts in native units. Never switch account margin or position mode."""
    require(a.adapter.supports(fields["product"], fields["symbol"]), "unsupported")
    spec = instrument(snapshot, fields)
    qty, price = amount(fields["quantity"]), amount(fields["price"])
    require(fields["position_mode"] == "net", "unsupported")
    require(qty >= amount(spec["minimum"]) and qty % amount(spec["step"]) == 0, "invalid")
    require(price % amount(spec["tick"]) == 0, "invalid")
    size = qty * amount(spec["contract_size"])
    require(size * price >= Decimal(spec.get("min_notional") or "0"), "limit")
    reducing = fields["reduce_only"]
    if fields["product"] == "swap":
        require(a.allow_swap and a.venue == "okx" and fields["margin_mode"] in ("isolated", "cross"), "disabled")
        positions = [p for p in snapshot["positions"] if p["symbol"] == fields["symbol"]
                     and p["margin_mode"] == fields["margin_mode"]]
        if reducing:
            # The venue's reduce-only instruction remains mandatory, including
            # when the last known position has changed since the snapshot.
            side = "LONG" if fields["side"] == "SELL" else "SHORT"
            require(any(p["side"] == side and qty <= amount(p["quantity"]) for p in positions), "limit")
        else:
            require(amount(fields["leverage"]) <= a.max_leverage, "limit")
            for p in snapshot["positions"]:
                require(p.get("margin_ratio") and amount(p["margin_ratio"]) > Decimal("1.2"), "limit")
    else:
        require(not reducing and fields["margin_mode"] == "cash" and amount(fields["leverage"]) == 1, "invalid")
    if "native" in fields:
        price = venue_native.validate(fields, spec)
    if not reducing:
        mark = amount(spec["mark_price"])
        require(abs(price - mark) <= mark * Decimal("0.05"), "limit")
    value = (size * price).quantize(Decimal("0.00000001"), rounding=ROUND_UP)
    require(value <= a.max_order, "limit")
    return value
