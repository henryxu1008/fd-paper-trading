"""Read-only, instantaneous changes to one captured book of practice positions."""

from collections import defaultdict
from decimal import Decimal

from ..errors import APIError
from . import risk, valuation
from .catalogue import MAINTENANCE, PAIRS
from .rules import ZERO, cash, is_cross, number, threshold
from .account_context import AccountContext
from .tape import SYNTHETIC, Tape, session_open


def _margin(pool: risk.Pool):
    if not pool.slope:
        return None
    return {
        "equity": number(pool.equity), "maintenance": number(cash(pool.maintenance, debit=True)),
        "ratio": number(pool.ratio()), "breach": pool.buffer <= 0,
        "warning": risk.margin_warning(pool.equity, pool.maintenance),
        "exiting": pool.exiting, "cross_offset": number(pool.offset),
        **pool.protection(),
    }


def _lot(trade, base, scenario, current, projected, fresh):
    """A cross edge belongs to the symbol, even on the opposite hedge leg."""
    symbol = trade.symbol
    plan = trade.plan or {}
    cross = is_cross(trade)
    isolated_edge = threshold(trade) if not cross else None
    slope = current.slope[symbol] if cross else (1 if trade.side == "LONG" else -1)
    exiting = projected.exiting if cross else plan.get("exit") == "LIQUIDATED"
    required = risk.maintenance(trade, scenario.marks[symbol])
    breach = projected.buffer <= 0 if cross else risk.isolated_breach(trade, scenario.marks[symbol])
    warning = (risk.margin_warning(projected.equity, projected.maintenance) if cross else
               risk.margin_warning(scenario.trades[trade.id], required))
    return {
        "id": str(trade.id), "symbol": symbol, "side": trade.side, "fresh": fresh,
        "quantity": number(trade.quantity), "entry": number(trade.entry_price), "leverage": trade.leverage,
        "margin_mode": "cross" if cross else "isolated", "collateral": number(trade.collateral),
        "offset": plan.get("cross_offset", "0"), "rate": plan.get("maintenance_rate", number(MAINTENANCE)),
        "maintenance": number(cash(risk.maintenance(trade, base.marks[symbol]), debit=True)),
        "projected_maintenance": number(cash(required, debit=True)),
        "liquidation_price": number(current.edges[symbol] if cross else isolated_edge),
        "projected_liquidation_price": number(projected.edges[symbol] if cross else isolated_edge),
        "direction": "below" if slope > 0 else "above" if slope < 0 else None,
        "value": number(base.trades[trade.id]),
        "change": number(scenario.trades[trade.id] - base.trades[trade.id]),
        "exiting": exiting, "breach": breach, "warning": warning,
    }


def project(book: valuation.Snapshot, now: int, shock: Decimal, overrides: dict[str, Decimal],
            tape: Tape = SYNTHETIC) -> dict:
    """Attribute changes to the same inventory, even when a margin threshold is crossed."""
    shocks = {symbol: overrides.get(symbol, shock) for symbol in book.frames}
    base = valuation.evaluate(book)
    scenario = valuation.evaluate(book, shocks) if any(shocks.values()) else base
    fresh = {symbol: frame.usable(now) for symbol, frame in book.frames.items()}
    lots = risk.cross_lots(book.trades)
    stale = any(not fresh[t.symbol] for t in lots)
    current = risk.Pool(book.wallet.available, lots, base.marks, values=base.trades, stale=stale)
    projected = (risk.Pool(book.wallet.available, lots, scenario.marks, values=scenario.trades, stale=stale)
                 if scenario is not base else current)
    # Notional is measured at current marks, without unfilled orders.
    exposure = defaultdict(lambda: dict(spot=ZERO, plans=ZERO, long=ZERO, short=ZERO,
                                        options=ZERO, option_notional=ZERO))
    changes = defaultdict(Decimal)
    breaches = defaultdict(int)
    warnings = defaultdict(int)
    positions = []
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
        notional = base.marks[symbol] * t.quantity / PAIRS[symbol].quote_per_usdt
        if t.product == "options":
            exposure[symbol]["options"] += base.trades[t.id]
            exposure[symbol]["option_notional"] += notional
            continue
        exposure[symbol][t.side.lower()] += notional
        lot = _lot(t, base, scenario, current, projected, not stale if is_cross(t) else fresh[symbol])
        positions.append(lot)
        if is_cross(t):
            continue
        if lot["breach"] or lot["exiting"]:
            breaches[symbol] += 1
        elif lot["warning"]:
            warnings[symbol] += 1
    for row in exposure.values():
        longs = row["spot"] + row["plans"] + row["long"]
        # Options have a kink at the strike. Only their underlying notional
        # enters gross; the scenario already reprices their intrinsic value.
        row["gross"] = cash(longs + row["short"] + row["option_notional"])
        row["linear_net"] = cash(longs - row["short"])
    invested = ("spot", "futures", "options", "copy_value")
    return {
        "time": now, "sequence": book.wallet.sequence, "shock_pct": number(shock),
        "equity": number(base.equity), "projected": number(scenario.equity),
        "change": number(scenario.equity - base.equity),
        "invested": number(sum(base.buckets[k] for k in invested)),
        "changes": {k: number(scenario.buckets[k] - base.buckets[k]) for k in invested},
        "assets": {key: number(value) for key, value in base.buckets.items()},
        "gross": number(sum((row["gross"] for row in exposure.values()), ZERO)),
        "linear_net": number(sum((row["linear_net"] for row in exposure.values()), ZERO)),
        "positions": positions,
        "cross": _margin(current),
        "projected_cross": _margin(projected),
        "rows": [{
            "symbol": symbol, "category": PAIRS[symbol].category,
            "mark": number(base.marks[symbol]), "projected": number(scenario.marks[symbol]),
            "fresh": fresh[symbol], "open": session_open(tape, PAIRS[symbol], now),
            "stress_reserve": number(current.stress_losses.get(symbol, ZERO)),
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
    # This owner-only endpoint has no writes. As in portfolio(), the ORM
    # keeps loaded fields after commit. Do not block a close during repricing.
    await exchange.session.commit()
    return project(book, now, shock, overrides, exchange.tape)
