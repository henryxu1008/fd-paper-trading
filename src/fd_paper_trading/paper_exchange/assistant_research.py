"""Read-only research from the *same* observations used by the answer.

No feed, session, model or execution handles. A missing projection is distinct
from a measured zero. The UI shows the inputs, scope and limits of each result.
"""

import re
from decimal import Decimal, InvalidOperation, localcontext

from ..strategy.indicators import rsi, sma
from .catalogue import PAIRS
from .ledger_facts import CASH_PATTERN, number

MINUTE = 60
SPAN = 20


def price(raw):
    # Keep malformed or non-finite local observations out of display,
    # indicator input and strategy sizing, even if the rest of a frame is OK.
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    if value.is_finite() and 0 < value < 10**22 and value.as_tuple().exponent >= -12:
        return value


def trend(snapshot, quote):
    """Compare the last 21 completed one-minute closes, never a partial bar."""
    detail = snapshot.get("detail") or {}
    end = snapshot["time"] // MINUTE * MINUTE
    if (not isinstance(detail, dict) or detail.get("symbol") != quote["symbol"] or detail.get("timeframe") != "1m"
            or quote["observed_at"] < end):
        return None
    start = end - (SPAN + 1) * MINUTE
    bars = detail.get("candles")
    if not isinstance(bars, list) or not all(isinstance(b, dict) and type(b.get("time")) is int for b in bars):
        return None
    closed = [b for b in bars if start <= b["time"] < end]
    if [b["time"] for b in closed] != list(range(start, end, MINUTE)):
        return None
    prices = [price(b.get("close")) for b in closed]
    if None in prices:
        return None
    series = list(map(float, prices))
    # A flat window has neither gains nor losses, so no directional RSI.
    strength = rsi(series) if min(prices) != max(prices) else None
    with localcontext() as context:
        context.prec = 50
        change = round((prices[-1] / prices[0] - 1) * 100, 6)
    short, long = round(sma(series, 5), 8), round(sma(series, SPAN), 8)
    return dict(
        start=start + MINUTE, end=end, closes=[number(p) for p in prices],
        unit=PAIRS[quote["symbol"]].quote, change_pct=number(change), sma5=short, sma20=long,
        rsi14=round(strength, 2) if strength is not None else None,
        direction="rising" if change > 0 and short > long else "falling" if change < 0 and short < long
        else "flat" if min(prices) == max(prices) else "mixed",
    )


def exposure(down, up):
    """Use gross notional, not equity. Do not net opposing positions or options."""
    gross = Decimal(down["gross"])
    if not gross or any(not r["fresh"] or not r["open"] for r in down["rows"]):
        return None
    rebound = {r["symbol"]: r["change"] for r in up["rows"]}
    return dict(
        gross=down["gross"], sequence=down["sequence"], at=down["time"],
        rows=[dict(symbol=r["symbol"], gross=r["gross"], mark=r["mark"], unit=PAIRS[r["symbol"]].quote,
                   share=number(round(Decimal(r["gross"]) * 100 / gross, 4)),
                   down=r["change"], up=rebound[r["symbol"]])
              for r in sorted(down["rows"], key=lambda r: (-Decimal(r["gross"]), r["symbol"]))],
    )


def attribution(report):
    """Split realized P&L by instrument. Open-only fills do not establish a result."""
    rows = report["instruments"]
    if not report["summary"]["closed"] or any(r["symbol"] not in PAIRS for r in rows):
        return None
    return dict(
        start=report["start"], at=report["end"] - 1,
        rows=[dict(symbol=r["symbol"], fills=r["fills"], closed=r["closed"], fees=r["fees"],
                   realized_pnl=r["realized_pnl"] if r["closed"] else None)
              for r in sorted(rows, key=lambda r: (not r["closed"], Decimal(r["realized_pnl"]), r["symbol"]))],
    )


def decision(event):
    """Only pass the fields consumed by the plan diagnostics view, never raw metadata."""
    result = {key: event[key] for key in ("at", "lane", "status", "reason", "version")}
    for key in ("bar_end", "sample"):
        value = event.get(key)
        if type(value) is int and 0 < value <= event["at"]:
            result[key] = value
    for key in ("signal", "quantity"):
        value = event.get(key)
        if isinstance(value, str) and re.fullmatch(CASH_PATTERN, value):
            result[key] = value
    if event.get("side") in ("BUY", "SELL"):
        result["side"] = event["side"]
    return result
