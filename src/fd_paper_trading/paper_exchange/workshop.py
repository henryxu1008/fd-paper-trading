"""Bounded in-sample template sweeps over a single venue candle snapshot."""

from decimal import Decimal
from uuid import UUID

from ..errors import APIError
from .jobs import BoundedJobs
from ..strategy.walk_forward import expand_grid, grid_size, sort_matrix
from . import strategies
from .tape import Tape


async def scan(tape: Tape, intent: dict, end: int) -> dict:
    base = strategies.validate(intent)
    grid = intent["grid"]
    # Bound the product before materialization. Empty, repeated or undeclared
    # values must not produce a misleading table of identical candidates.
    if (not 2 <= grid_size(grid) <= strategies.SCAN_LIMIT
            or not grid.keys() <= base.params.keys()
            or any(len(values) != len(set(values)) for values in grid.values())):
        raise APIError("invalid_strategy", "Check the parameter grid and number of combinations")
    specs = [strategies.validate({**intent, "params": {**base.params, **choice}})
             for choice in expand_grid(grid)]
    result = await strategies.backtests(tape, specs, Decimal(intent["budget"]), end)
    matrix = [
        {"params": row["params"], "equity": row["equity"],
         "stats": {k: row[k] for k in ("return_pct", "drawdown_pct", "trades", "fees", "position")}}
        for row in result.pop("rows")
    ]
    return {**result, "symbol": base.symbol, "template": base.template, "in_sample": True,
            "rows": sort_matrix(matrix, "return_pct")}


class Workshop(BoundedJobs):
    def __init__(self, telemetry=None, *, pool=None):
        super().__init__("scan", telemetry, pool=pool)
        self.previews = BoundedJobs("preview", telemetry, pool=pool, rate=5, burst=15)

    async def preview(self, owner: UUID, tape: Tape, intent: dict, end: int) -> dict:
        return await self.previews.submit(owner, strategies.backtest, tape, intent, end)

    async def run(self, owner: UUID, tape: Tape, intent: dict, end: int) -> dict:
        return await self.submit(owner, scan, tape, intent, end)

    async def drain(self):
        await super().drain()
        await self.previews.drain()
