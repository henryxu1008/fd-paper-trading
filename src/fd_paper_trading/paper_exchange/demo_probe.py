"""Credential-free OKX Demo reachability and a bounded spot post-only preview."""
import asyncio
import re
import time
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext

from .venue_adapter import Adapter, DEFAULT_SPOT, okx_id
from .order_wire import _AMOUNT, require
from .venue_markets import spot_rules
from .sandbox import SandboxError, demo_public, sandbox_adapter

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


def _proposal(clock, instrument, ticker, before, after, symbol=DEFAULT_SPOT[0]):
    server, sample = _timestamp(clock), _timestamp(ticker)
    skew = server - (before + after) // 2
    require(0 <= after - before < 10_000 and abs(skew) <= MAX_SKEW_MS, "clock")
    require(-5_000 <= server - sample <= MAX_QUOTE_AGE_MS, "stale")
    require(all(row.get("instType") == "SPOT" and row.get("instId") == okx_id(symbol)
                for row in (instrument, ticker)), "spec")
    rules = spot_rules(instrument, symbol, False)
    require(rules, "spec")
    tick, step, minimum = (_decimal(rules[k]) for k in ("tick", "step", "minimum"))
    bid, ask = (_decimal(ticker.get(k)) for k in ("bidPx", "askPx"))
    require(ask > bid and bid % tick == 0 and ask % tick == 0, "spec")
    # Never cross the observed book. OKX must also enforce post-only at arrival.
    price = (bid * Decimal("0.98") / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    require(0 < price < bid, "spec")
    quantity = (max(minimum, Decimal("2") / price) / step).to_integral_value(rounding=ROUND_CEILING) * step
    require(price * quantity <= MAX_USDT, "limit")
    return dict(symbol=symbol, side="BUY", price=_format(price), quantity=_format(quantity),
                value=format((price * quantity).normalize(), "f"), tick=_format(tick), step=_format(step),
                minimum=_format(minimum), bid=_format(bid), ask=_format(ask), skew_ms=skew,
                sampled_at=sample // 1000, checked_at=after // 1000, expires_at=after // 1000 + PREVIEW_SECONDS)


async def probe(adapter: Adapter | None = None, symbol: str | None = None):
    """No keys are accepted, even if the operator has configured a live account."""
    adapter = adapter or sandbox_adapter("okx")
    site = adapter.site
    symbol = adapter.symbols[0] if symbol is None else symbol
    require(adapter.venue == "okx" and adapter.demo and adapter.supports("spot", symbol), "spec")
    inst = okx_id(symbol)
    before = time.time_ns() // 1_000_000
    results = await asyncio.gather(
        demo_public(site, "clock", {}),
        demo_public(site, "instrument", {"instType": "SPOT", "instId": inst}),
        demo_public(site, "ticker", {"instId": inst}),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, SandboxError):
            raise result
        require(isinstance(result, dict))
    with localcontext() as ctx:
        ctx.prec = 96
        return dict(_proposal(*results, before, time.time_ns() // 1_000_000, symbol), site=site.value)
