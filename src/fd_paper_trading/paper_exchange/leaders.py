"""Rankings and copy decisions from the same completed bars and actual template fills."""

import asyncio
from decimal import Decimal
from functools import lru_cache

from ..execution.costs import CostModel
from ..marketdata.provider import Bar
from ..strategy.backtester import build_evaluator, replay
from ..strategy.spec import TemplateSpec
from .catalogue import DAY, GRANT, SPOT_FEE, TIMEFRAMES
from .tape import SYNTHETIC, Tape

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


@lru_cache(maxsize=36)
def _score(name: str, bars: tuple[Bar, ...]) -> dict:
    symbol, template, params = EXAMPLES[name]
    spec = TemplateSpec(kind="template", symbol=symbol, template=template, params=params)
    run = asyncio.run(replay(
        list(bars), build_evaluator(spec), GRANT, measure_from=len(bars) - WINDOW // STEP,
        costs=COSTS, asset_class="crypto", settlement_rule="T+0",
    ))
    return {
        "id": name, "symbol": symbol, "template": template, "params": params,
        "equity": [float(GRANT), *(float(value) for _, value in run.equity_points)],
        "return_pct": round(run.stats["total_return"] * 100, 4),
        "drawdown_pct": round(run.stats["max_drawdown"] * 100, 4),
        "trades": run.stats["trade_count"], "position": str(run.ending_position),
        "delta": str(run.last_bar_delta), "end": bars[-1].ts + STEP,
    }


async def example(tape: Tape, name: str, end: int) -> dict | None:
    symbol, _, params = EXAMPLES[name]
    # Align scheduled buys to UTC. A rolling 126-bar window alone would make
    # every last candle a DCA buy (126 is divisible by six).
    count = WINDOW // STEP + (end // STEP) % params.get("interval_bars", 1)
    rows = (await asyncio.to_thread(tape.completed, symbol, end, count) if tape is SYNTHETIC
            else tape.completed(symbol, end, count))
    if len(rows) != count or any(r["time"] != end - (count - i) * STEP for i, r in enumerate(rows)):
        return None
    bars = tuple(Bar(ts=r["time"], open=Decimal(r["open"]), high=Decimal(r["high"]), low=Decimal(r["low"]),
                     close=Decimal(r["close"]), volume=Decimal(str(r["volume"]))) for r in rows)
    return await asyncio.to_thread(_score, name, bars)


async def leaderboard(now: int, tape: Tape = SYNTHETIC) -> dict:
    end = now - now % STEP
    results = await asyncio.gather(*(example(tape, name, end) for name in EXAMPLES))
    ranked = sorted((row for row in results if row), key=lambda row: (-row["return_pct"], row["id"]))
    return {
        "start": end - WINDOW, "end": end, "interval": STEP, "source": tape.name,
        "initial": str(GRANT), "fee": str(SPOT_FEE), "leaders": ranked,
        "waiting": [name for name, row in zip(EXAMPLES, results) if row is None],
    }
