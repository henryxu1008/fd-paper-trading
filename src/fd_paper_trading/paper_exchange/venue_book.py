"""Exact, currency-preserving journal entries. Market marks never enter the cash ledger."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from decimal import Decimal, localcontext
from itertools import combinations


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
    fields = ("kind", "id", "at", "millisecond", "symbol", "product", "side", "quantity", "price", "order_id")
    item = {key: row[key] for key in fields if row.get(key) is not None}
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


def _within_second(millis, levels, opening, observed):
    """Can an unresolved observation fall inside one tied settlement batch?

    An exact timestamp puts all earlier batches before this one. A receipt
    without subsecond precision can fall anywhere in its own second. Treat
    all legs of each receipt as one change, including base-asset fees.
    """
    batches, untimed = defaultdict(list), []
    balance = opening
    for stamp, value in zip(millis, levels, strict=True):
        (untimed if stamp is None else batches[stamp]).append(value - balance)
        balance = value
    balance = opening
    for batch in (batches.values() if batches else [[]]):
        tied = batch + untimed
        delta = observed - balance
        # Bound work even on a large import. For a crowded tie, retain
        # uncertainty beyond the recorded sequence and first/last changes.
        if len(tied) > 1:
            total = sum(tied)
            if delta == total or delta in tied or total - delta in tied:
                return True
            if len(tied) <= 12 and any(sum(parts) == delta for n in range(2, len(tied) - 1)
                                       for parts in combinations(tied, n)):
                return True
        balance += sum(batch)
    return False


def checkpoints(prior, previous, lines, postings, at, *, observed_from=None, cash_through=None):
    """Preserve unexplained cash observations even if today's net change later becomes zero.

    Only a receipt can close a gap. Replay in event order and group legs of
    the same receipt before comparing, including fees paid in the base asset.
    """
    with localcontext() as ctx:
        ctx.prec = 120
        by_asset = {r["asset"]: r for r in lines}
        balances = {r["asset"]: Decimal(r["opening"]) for r in lines}
        times, millis, values = defaultdict(list), defaultdict(list), defaultdict(list)
        for receipt in postings:
            changed = set()
            for leg in receipt["legs"]:
                asset = leg["asset"]
                if Decimal(leg["amount"]):
                    balances[asset] += Decimal(leg["amount"])
                    changed.add(asset)
            for asset in changed:
                times[asset].append(receipt["at"])
                millis[asset].append(receipt.get("millisecond"))
                values[asset].append(balances[asset])

        def evidenced(asset, observed, when, requested):
            # A balance can have been sampled at any point during its read,
            # never during a subsequent history request. Keep changes from
            # different seconds ordered, even when several seconds overlap.
            instants, levels = times[asset], values[asset]
            start = bisect_left(instants, when if requested is None else requested)
            end = bisect_right(instants, when, lo=start)
            if observed in levels[max(start - 1, 0):end]:
                return True
            while start < end:
                stop = bisect_right(instants, instants[start], start, end)
                if stop - start > 1:
                    initial = levels[start - 1] if start else Decimal(by_asset[asset]["opening"])
                    if _within_second(millis[asset][start:stop], levels[start:stop], initial, observed):
                        return True
                start = stop
            return False

        outstanding = []
        for gap in prior:
            asset = gap["asset"]
            if evidenced(asset, Decimal(gap["observed"]), gap["at"], gap.get("observed_from")):
                continue
            outstanding.append(gap)
        for asset, row in by_asset.items():
            observed, difference = Decimal(row["closing"]), Decimal(row["difference"])
            delta = observed - Decimal(previous.get(asset, "0"))
            # An event can precede the reported balance. Only retain an
            # unexplained observation when the balance itself moved further.
            # OKX returns trading balances and swap positions on separate
            # requests. A later positions read cannot explain earlier cash.
            requested, through = observed_from, at
            if cash_through is not None:
                if asset.startswith("SWAP:"):
                    requested = cash_through
                else:
                    through = cash_through
            if delta * difference > 0 and not evidenced(asset, observed, through, requested):
                gap = dict(asset=asset, at=through, observed=row["closing"], expected=row["expected"],
                           difference=row["difference"])
                if requested is not None and requested < through:
                    gap["observed_from"] = requested
                outstanding.append(gap)
        return outstanding


def receipts_after_sample(receipts, lines, cash_through):
    """Identify the unique chronological suffix missing from the sampled balance.

    History can be newer than the balance sampled in the same second. Match
    a whole receipt across all its currencies. A payment already in the
    opening cannot also explain an unrelated later movement.
    """
    with localcontext() as ctx:
        ctx.prec = 120
        changes, earliest, latest = [], [], []
        required, excluded = set(), set()
        assets = set()
        for index, item in enumerate(receipts):
            if item.get("incomplete"):
                return None
            legs = defaultdict(Decimal)
            for leg in item["legs"]:
                legs[leg["asset"]] += Decimal(leg["amount"])
            changes.append(legs)
            assets.update(legs)
            at = item["at"]
            earliest.append((at, item.get("millisecond", 0)))
            latest.append((at, item.get("millisecond", 999)))
            # Cash and contracts can be acquired on separate requests.
            for asset, value in legs.items():
                if not value:
                    continue
                if asset.startswith("SWAP:"):
                    if at < cash_through:
                        excluded.add(index)
                elif at > cash_through:
                    required.add(index)

        missing = {r["asset"]: Decimal(r["difference"]) for r in lines if r["asset"] in assets}
        if not any(missing.values()) and not required:
            return set()
        if required & excluded:
            return None
        pending = {k: v for k, v in missing.items() if v}
        candidates = set(range(len(changes)))
        if len(changes) > 12:
            # Never guess a split within a crowded tie. Whole batches with
            # strictly ordered timestamps can still prove a unique cutoff.
            cutoff = None
            last_excluded = max(excluded, default=-1)
            first_required = min(required, default=len(changes))
            untimed = {p["at"] for p in receipts if "millisecond" not in p}
            for i in reversed(range(len(changes))):
                for asset, value in changes[i].items():
                    pending[asset] = pending.get(asset, 0) - value
                    if not pending[asset]:
                        del pending[asset]
                if not pending and last_excluded < i <= first_required:
                    same_second = i and earliest[i - 1][0] == earliest[i][0]
                    if cutoff is not None or (same_second and (
                        earliest[i][0] in untimed or latest[i - 1] >= earliest[i]
                    )):
                        return None
                    cutoff = i
            return set(range(cutoff, len(changes))) if cutoff is not None else None

        match = None
        optional = candidates - required - excluded
        for n in range(len(optional) + 1):
            for part in combinations(optional, n):
                chosen = required.union(part)
                if not chosen:
                    continue
                # Untimed receipts may occur anywhere within their second.
                before = max((earliest[i] for i in candidates - chosen), default=(-1, 0))
                if before > min(latest[i] for i in chosen):
                    continue
                if all(sum(changes[i].get(asset, 0) for i in chosen) == missing.get(asset, 0)
                       for asset in assets):
                    if match is not None:
                        return None
                    match = chosen
        return match


def explains_offset(receipts, entries, gaps, opening, closing, until):
    """A net-zero batch needs an actual intermediate observation to be booked."""
    if any(Decimal(r["difference"]) for r in statement({}, {}, receipts)):
        return False
    prior = checkpoints(gaps, closing, statement(opening, closing, entries), entries, until)
    if not prior:
        return False
    ordered = sorted(entries + receipts, key=lambda p: (p["at"], p.get("millisecond", 1000)))
    return not checkpoints(prior, closing, statement(opening, closing, ordered), ordered, until)
