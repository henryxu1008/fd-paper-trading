"""Exact, currency-preserving journal entries. Market marks never enter the cash ledger."""
from collections import defaultdict
from decimal import Decimal, localcontext


def money(value):
    return format(value, "f") if value else "0"


def valuation(balances):
    with localcontext() as ctx:
        ctx.prec = 110
        total, unpriced = Decimal(0), []
        for balance in balances:
            quantity = Decimal(balance["total"])
            price = Decimal(balance["price"] or "0")
            if price > 0:
                total += quantity * price
            elif quantity:
                unpriced.append(balance["asset"])
        return total, sorted(unpriced)


def amounts(view):
    # Marked derivative equity includes unrealized P&L. Verify settled cash
    # and net position sizes separately, in their own currencies and units.
    with localcontext() as ctx:
        ctx.prec = 110
        result = {b["asset"]: b.get("cash") or b["total"] for b in view["balances"]}
        contracts = defaultdict(Decimal)
        for p in view["positions"]:
            contracts["SWAP:" + p["symbol"]] += Decimal(p["quantity"]) * (1 if p["side"] == "LONG" else -1)
        return result | {key: money(size) for key, size in contracts.items()}


def balanced(view):
    with localcontext() as ctx:
        ctx.prec = 64
        return all(Decimal(b["free"]) + Decimal(b["locked"]) == Decimal(b["total"]) for b in view["balances"])


def posting(row):
    """Convert one validated, immutable venue receipt to signed changes."""
    legs = []

    def add(asset, amount, role):
        legs.append(dict(asset=asset, amount=money(Decimal(amount)), role=role))

    kind = row["kind"]
    item = {key: row[key] for key in ("kind", "id", "at", "symbol", "product", "side", "quantity", "price", "order_id")
            if row.get(key) is not None}
    with localcontext() as ctx:
        ctx.prec = 110
        if kind in ("transfer", "deposit", "withdrawal"):
            add(row["asset"], row["amount"], "external")
            if Decimal(row["fee"]):
                add(row["asset"], row["fee"], "fee")
        elif kind == "funding":
            if row["fee"] is None or row.get("cash_change") is None:
                return dict(item, legs=[], incomplete=True)
            item.update(payment=row["fee"], currency=row["fee_asset"])
            add(row["fee_asset"], row["cash_change"], "funding")
        else:
            if (not row["side"] or not Decimal(row["quantity"] or "0") or not Decimal(row["price"] or "0")
                    or row["fee"] is None):
                return dict(item, legs=[], incomplete=True)
            signed = Decimal(row["quantity"]) * (1 if row["side"] == "BUY" else -1)
            if row["product"] == "spot":
                add(row["symbol"][:-4], signed, "trade")
                quote = Decimal(row["quote"]) if row.get("quote") else abs(signed) * Decimal(row["price"])
                add("USDT", -quote if signed > 0 else quote, "trade")
            else:
                add("SWAP:" + row["symbol"], signed, "trade")
                if row.get("pnl") is None:
                    item["incomplete"] = True
                else:
                    add("USDT", row["pnl"], "pnl")
            add(row["fee_asset"], row["fee"], "fee")
            if kind == "fill" and not row.get("order_id"):
                item["incomplete"] = True
    return dict(item, legs=legs)


ROLES = ("trade", "pnl", "funding", "external", "fee")


def statement(opening, closing, postings):
    totals = defaultdict(lambda: dict.fromkeys(ROLES, Decimal(0)))
    with localcontext() as ctx:
        ctx.prec = 120
        for item in postings:
            for leg in item["legs"]:
                totals[leg["asset"]][leg["role"]] += Decimal(leg["amount"])
        result = []
        for asset in sorted(opening.keys() | closing.keys() | totals.keys(), key=lambda a: (a != "USDT", a)):
            start, end = opening.get(asset, "0"), closing.get(asset, "0")
            sums = totals[asset]
            expected = Decimal(start) + sum(sums.values())
            result.append(dict(asset=asset, opening=start, closing=end, expected=money(expected),
                               difference=money(Decimal(end) - expected), **{k: money(v) for k, v in sums.items()}))
    return result
