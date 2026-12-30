"""Execution measurements from frozen evidence. No session, market feed or order client."""
from collections import defaultdict
from decimal import Decimal, localcontext

from .ledger_facts import ORDER_FILLS, PRICE_STEP, ZERO, number

LIMIT = 200
STEP = Decimal("0.0001")


def elapsed(start, end):
    return end - start if start is not None and end is not None and end >= start else None


def slippage(price, benchmark, side):
    if (price is None or benchmark is None or Decimal(benchmark) <= 0 or Decimal(price) <= 0
            or side not in ("BUY", "LONG", "SELL", "SHORT")):
        return None
    with localcontext() as ctx:
        ctx.prec = 110
        factor = 10000 if side in ("BUY", "LONG") else -10000
        return number(((Decimal(price) / Decimal(benchmark) - 1) * factor).quantize(STEP))


def verified_fills(fills, side, quantity, filled, product="spot"):
    """A cumulative receipt alone cannot establish a price or a first fill."""
    if not fills or filled is None or quantity is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 110
        qty = total = ZERO
        fees = defaultdict(Decimal)
        for fill in fills:
            size, price = Decimal(fill.get("quantity") or 0), Decimal(fill.get("price") or 0)
            if fill.get("side") != side or size <= 0 or price <= 0:
                return None
            quote = fill.get("quote") if product == "spot" else None
            gross = Decimal(quote) if quote is not None else size * price
            if gross <= 0:
                return None
            total += gross
            qty += size
            if fill.get("fee") is not None and fill.get("fee_asset"):
                fees[fill["fee_asset"]] += Decimal(fill["fee"])
        if qty != Decimal(filled) or qty > Decimal(quantity):
            return None
        return total / qty, qty, {key: number(value) for key, value in fees.items()}


def _pct(filled, quantity):
    if filled is None or not quantity or not ZERO <= Decimal(filled) <= Decimal(quantity) or Decimal(quantity) <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 110
        return number((Decimal(filled) * 100 / Decimal(quantity)).quantize(STEP))


def _metrics(side, price, benchmark, reference, filled, quantity, *, ack=None, first=None,
             cancel=None, outcome=None, signal=None):
    with localcontext() as ctx:
        ctx.prec = 110
        if not reference or Decimal(reference) <= 0:
            benchmark = reference = None
        return dict(benchmark=benchmark, benchmark_price=reference,
                    average_price=number(Decimal(price).quantize(PRICE_STEP)) if price is not None else None,
                    slippage_bps=slippage(price, reference, side), fill_pct=_pct(filled, quantity),
                    ack_seconds=ack, first_fill_seconds=first, cancel_seconds=cancel,
                    cancel_outcome=outcome, signal_seconds=signal)


def paper(order, close=None):
    entries, created = order["entries"], order["created_at"]
    intent = entries[0]
    first = next((e["time"] for e in entries if e["kind"] in ORDER_FILLS), None)
    canceled = any(e["kind"] == "CANCEL" and e["request_id"] and not e.get("reason") for e in entries)
    # Explicit paper cancellations settle in the requesting ledger transaction.
    signal = intent.get("sample") if intent.get("reason") == "SIGNAL" else None
    if intent.get("mode") == "fills" and signal is not None:
        signal = intent.get("signal_at")
    benchmark, reference = "arrival", intent.get("arrival_price")
    if close is not None:
        benchmark, reference = "signal_close", close
    side = order["side"]
    if intent["kind"] == "COPY_CLOSE":
        side = "SELL" if side == "LONG" else "BUY"
    return _metrics(side, order["price"], benchmark, reference, order["filled"], order["quantity"],
                    first=elapsed(created, first), cancel=0 if canceled else None,
                    outcome="canceled" if canceled else None, signal=elapsed(signal, created))


def trusted_execution(row, pending):
    return not (row.conflict or row.fill_conflict or pending
                or row.attention in ("unknown", "submitting", "cancel_pending", "unverified"))


def remote(row, changes, fills, *, entry=None, created=None, pending=False, native_group=False):
    # Changes are in append order, not exchange time. An imported sync must
    # never supply a local request or confirm a local cancellation.
    sent = cancel = ack = confirmed = outcome = None
    local = [e for e in changes if e["operation"] not in ("gap", "sync")]
    for i, e in enumerate(local):
        op = e["operation"]
        if op == "place_intent" and sent is None:
            sent = e["at"]
        if op == "cancel_intent" and cancel is None:
            # A refused dispatch restores the prior state. Its later terminal
            # observation cannot confirm that the refused cancellation succeeded.
            if i + 1 < len(local) and local[i + 1]["operation"] == "not_sent":
                continue
            cancel, outcome = e["at"], "pending"
        if op not in ("place", "fetch", "cancel") or row.conflict:
            continue
        # An untriggered native conditional can have a verified group but
        # no fill-bearing order ID. Never use the group ID to link trades.
        linked = e["venue_order_id"] == row.venue_order_id if e["venue_order_id"] else native_group
        if not linked or e["status"] in ("unknown", "submitting", "cancel_pending"):
            continue
        if ack is None and op in ("place", "fetch") and sent is not None:
            ack = e["at"]
        if outcome == "pending" and e["status"] == row.status and op in ("cancel", "fetch"):
            if row.status == "canceled":
                outcome, confirmed = "canceled", e["at"]
            elif row.status in ("filled", "rejected"):
                outcome = "lost"

    filled = row.filled if trusted_execution(row, pending) else None
    priced = None if row.opening_unitemized else verified_fills(fills, row.side, row.quantity, filled, row.product)
    first = min((f["at"] for f in fills), default=None) if priced else None
    leg = entry or {}
    return _metrics(row.side, priced[0] if priced else None, "paper_fill", leg.get("price"), filled, row.quantity,
                    ack=elapsed(sent, ack), first=elapsed(created if created is not None else sent, first),
                    cancel=elapsed(cancel, confirmed), outcome=outcome,
                    signal=elapsed(leg.get("sample"), created))


def _mean(items):
    values = [Decimal(v) for v in items if v is not None]
    with localcontext() as ctx:
        ctx.prec = 110
        avg = (sum(values, ZERO) / len(values)).quantize(STEP) if values else None
        return dict(value=number(avg), samples=len(values))


def summarize(origin, rows):
    attempts = [r["cancel_outcome"] for r in rows if r["cancel_outcome"]]
    averages = {k: _mean(r[k] for r in rows)
                for k in ("fill_pct", "ack_seconds", "first_fill_seconds", "cancel_seconds")}
    # Never pool signal close, arrival and delegated paper fill benchmarks.
    benchmarks = sorted({r["benchmark"] for r in rows if r["benchmark"]})
    return dict(origin=origin, orders=len(rows), **averages, cancel_attempts=len(attempts),
                cancel_pending=attempts.count("pending"), cancel_lost=attempts.count("lost"),
                cancel_pct=_mean(100 if x == "canceled" else 0 for x in attempts if x != "pending"),
                slippage=[dict(benchmark=b, bps=_mean(r["slippage_bps"] for r in rows if r["benchmark"] == b))
                          for b in benchmarks])
