"""Credential-free OKX Demo reachability and a bounded BTC-USDT post-only preview."""
import asyncio
import re
import time
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext

from .demo_site import DemoSite
from .order_wire import _AMOUNT, require
from .sandbox import SandboxError, demo_public

INSTRUMENT = "BTC-USDT"
MAX_USDT = Decimal("10")
PREVIEW_SECONDS = 60
MAX_SKEW_MS = 20_000
MAX_QUOTE_AGE_MS = 15_000


def _decimal(value):
    require(isinstance(value, str) and _AMOUNT.fullmatch(value) and Decimal(value) > 0, "spec")
    return Decimal(value)


def _timestamp(row):
    value = row.get("ts")
    require(isinstance(value, str) and re.fullmatch("[0-9]{13}", value), "clock")
    return int(value)


def _format(number):
    value = format(number.normalize(), "f")
    require(re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,8})?", value), "spec")
    return value


def _proposal(clock, instrument, ticker, before, after):
    server, sample = _timestamp(clock), _timestamp(ticker)
    skew = server - (before + after) // 2
    require(0 <= after - before < 10_000 and abs(skew) <= MAX_SKEW_MS, "clock")
    require(-5_000 <= server - sample <= MAX_QUOTE_AGE_MS, "stale")
    require(all(row.get("instType") == "SPOT" and row.get("instId") == INSTRUMENT
                for row in (instrument, ticker)), "spec")
    require(instrument.get("baseCcy") == "BTC" and instrument.get("quoteCcy") == "USDT"
            and instrument.get("state") == "live", "spec")
    tick, step, minimum = (_decimal(instrument.get(k)) for k in ("tickSz", "lotSz", "minSz"))
    bid, ask = (_decimal(ticker.get(k)) for k in ("bidPx", "askPx"))
    require(ask > bid and bid % tick == 0 and ask % tick == 0, "spec")
    # Never cross the observed book. OKX must also enforce post-only at arrival.
    price = (bid * Decimal("0.98") / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    require(0 < price < bid, "spec")
    quantity = (max(minimum, Decimal("2") / price) / step).to_integral_value(rounding=ROUND_CEILING) * step
    require(price * quantity <= MAX_USDT, "limit")
    return dict(symbol="BTCUSDT", side="BUY", price=_format(price), quantity=_format(quantity),
                value=format((price * quantity).normalize(), "f"), tick=_format(tick), step=_format(step),
                minimum=_format(minimum), bid=_format(bid), ask=_format(ask), skew_ms=skew,
                sampled_at=sample // 1000, checked_at=after // 1000, expires_at=after // 1000 + PREVIEW_SECONDS)


async def probe(site: DemoSite | None = None):
    """No keys are accepted, even if the operator has configured a live account."""
    if site is None:
        site = DemoSite.configured()
    before = time.time_ns() // 1_000_000
    results = await asyncio.gather(
        demo_public(site, "clock", {}),
        demo_public(site, "instrument", {"instType": "SPOT", "instId": INSTRUMENT}),
        demo_public(site, "ticker", {"instId": INSTRUMENT}),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, SandboxError):
            raise result
        require(isinstance(result, dict))
    with localcontext() as ctx:
        ctx.prec = 96
        return dict(_proposal(*results, before, time.time_ns() // 1_000_000), site=site.value)
