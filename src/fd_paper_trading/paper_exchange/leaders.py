"""A public, read-only showcase of built-in templates on the local price history."""

import asyncio
from decimal import Decimal
from functools import lru_cache

from ..execution.costs import CostModel
from ..marketdata.provider import Bar
from ..strategy.backtester import build_evaluator, replay
from ..strategy.spec import TemplateSpec
from .catalogue import DAY, GRANT, PAIRS, SPOT_FEE, TICK, TIMEFRAMES
from .market import candles

# Fixed examples. The endpoint accepts no strategy payload, code or external data.
EXAMPLES = {
    "atlas": ("BTCUSDT", "sma_cross", {"fast": 5, "slow": 15, "quantity": 0.12}),
    "iris": ("ETHUSDT", "rsi_reversion", {"period": 7, "oversold": 35, "overbought": 65, "quantity": 3}),
    "lyra": ("SOLUSDT", "bollinger_breakout", {"period": 12, "std_mult": 1.5, "quantity": 90}),
    "orion": ("BNBUSDT", "macd_cross", {"fast": 6, "slow": 13, "signal": 4, "quantity": 12}),
    "kai": ("LTCUSDT", "dca", {"interval_bars": 6, "quantity": 8}),
    "nova": ("XRPUSDT", "sma_cross", {"fast": 3, "slow": 9, "quantity": 7000}),
}
COSTS = CostModel(enabled=True, commission_rate=SPOT_FEE, slippage_bps=Decimal(0), stamp_tax_rate=Decimal(0))
STEP = TIMEFRAMES["4h"]
WINDOW = 21 * DAY


def _series(symbol: str, end: int) -> list[Bar]:
    rows = candles(PAIRS[symbol], end - TICK, "4h", WINDOW // STEP)
    return [
        Bar(
            ts=row["time"], open=Decimal(row["open"]), high=Decimal(row["high"]),
            low=Decimal(row["low"]), close=Decimal(row["close"]), volume=Decimal(str(row["volume"])),
        )
        for row in rows
    ]


async def _rank(end: int) -> list[dict]:
    results = []
    for name, (symbol, template, params) in EXAMPLES.items():
        spec = TemplateSpec(kind="template", symbol=symbol, template=template, params=params)
        run = await replay(
            _series(symbol, end), build_evaluator(spec), GRANT,
            costs=COSTS, asset_class="crypto", settlement_rule="T+0",
        )
        # Start at the actual grant, including it in the displayed curve.
        equity = [float(GRANT), *(float(value) for _, value in run.equity_points)]
        results.append({
            "id": name, "symbol": symbol, "template": template, "params": params,
            "equity": equity, "return_pct": round(run.stats["total_return"] * 100, 4),
            "drawdown_pct": round(run.stats["max_drawdown"] * 100, 4),
            "trades": run.stats["trade_count"],
        })
    return sorted(results, key=lambda row: (-row["return_pct"], row["id"]))


@lru_cache(maxsize=2)
def _completed(end: int) -> dict:
    # Called on a worker thread. Cache the result, never the replay coroutine.
    return {
        "start": end - WINDOW, "end": end, "interval": STEP,
        "initial": str(GRANT), "fee": str(SPOT_FEE), "leaders": asyncio.run(_rank(end)),
    }


def leaderboard(now: int) -> dict:
    """Only score closed candles. An unfinished 4h bar cannot change the ranking."""
    return _completed(now - now % STEP)
