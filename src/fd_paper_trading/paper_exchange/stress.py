"""Read-only, instantaneous changes to one captured book of practice positions."""

from collections import defaultdict
from decimal import Decimal

from ..errors import APIError
from . import risk, valuation
from .catalogue import PAIRS
from .rules import ZERO, cash, is_cross, number
from .account_context import AccountContext
from .tape import SYNTHETIC, Tape, session_open


def _margin(lots, available, marks):
    if not lots:
        return None
    pool = risk.Pool(available, lots, marks)
    return {
        "equity": number(pool.equity), "maintenance": number(cash(pool.maintenance, debit=True)),
        "ratio": number(pool.ratio()), "breach": pool.buffer <= 0,
        "warning": risk.margin_warning(pool.equity, pool.maintenance),
        "exiting": any(t.plan.get("exit") == "LIQUIDATED" for t in lots),
    }


def project(book: valuation.Snapshot, now: int, shock: Decimal, overrides: dict[str, Decimal],
            tape: Tape = SYNTHETIC) -> dict:
    """Attribute changes to the same inventory, even when a margin threshold is crossed."""
    shocks = {symbol: overrides.get(symbol, shock) for symbol in book.frames}
    base = valuation.evaluate(book)
    scenario = valuation.evaluate(book, shocks)
    # Notional is measured at current marks, without unfilled orders.
    exposure = defaultdict(lambda: dict(spot=ZERO, plans=ZERO, long=ZERO, short=ZERO, options=ZERO))
    changes = defaultdict(Decimal)
    breaches = defaultdict(int)
    warnings = defaultdict(int)
    for symbol, value in base.holdings.items():
        exposure[symbol]["spot"] = value
        changes[symbol] += scenario.holdings[symbol] - value
    for p in book.plans:
        if p.quantity > 0:
            exposure[p.symbol]["plans"] += base.plans[p.id] - p.cash
            changes[p.symbol] += scenario.plans[p.id] - base.plans[p.id]
    for t in book.trades:
        if t.status != "ACTIVE":
            continue
        symbol = t.symbol
        changes[symbol] += scenario.trades[t.id] - base.trades[t.id]
        if t.product == "options":
            exposure[symbol]["options"] += base.trades[t.id]
            continue
        exposure[symbol][t.side.lower()] += base.marks[symbol] * t.quantity / PAIRS[symbol].quote_per_usdt
        if is_cross(t):
            continue
        mark = scenario.marks[symbol]
        if risk.isolated_breach(t, mark) or (t.plan or {}).get("exit") == "LIQUIDATED":
            breaches[symbol] += 1
        elif risk.margin_warning(scenario.trades[t.id], risk.maintenance(t, mark)):
            warnings[symbol] += 1
    lots = risk.cross_lots(book.trades)
    invested = ("spot", "futures", "options", "copy_value")
    return {
        "time": now, "sequence": book.wallet.sequence, "shock_pct": number(shock),
        "equity": number(base.equity), "projected": number(scenario.equity),
        "change": number(scenario.equity - base.equity),
        "invested": number(sum(base.buckets[k] for k in invested)),
        "changes": {k: number(scenario.buckets[k] - base.buckets[k]) for k in invested},
        "cross": _margin(lots, book.wallet.available, base.marks),
        "projected_cross": _margin(lots, book.wallet.available, scenario.marks),
        "rows": [{
            "symbol": symbol, "category": PAIRS[symbol].category,
            "mark": number(base.marks[symbol]), "projected": number(scenario.marks[symbol]),
            "fresh": book.frames[symbol].tradable, "open": session_open(tape, PAIRS[symbol], now),
            "shock_pct": number(shocks[symbol]), "change": number(changes[symbol]),
            "breaches": breaches[symbol], "warnings": warnings[symbol],
            **{k: number(cash(v)) for k, v in exposure[symbol].items()},
        } for symbol in sorted(exposure)],
    }


async def stress(exchange: AccountContext, shock: Decimal, overrides: dict[str, Decimal]) -> dict:
    wallet = await valuation.read_wallet(exchange)
    if wallet is None:
        # The initial grant belongs only to the normal wallet / trading path.
        raise APIError("wallet_changed", "Open the wallet before analysing positions", 409)
    now = exchange.clock()
    now -= now % exchange.tape.tick
    book = await valuation.snapshot(exchange, wallet, now)
    return project(book, now, shock, overrides, exchange.tape)
