"""Bounded in-sample template sweeps over a single venue candle snapshot."""

import asyncio
from decimal import Decimal
from uuid import UUID

from ..api.errors import APIError
from ..execution.service import RateLimiter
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


class BoundedJobs:
    """Per-instance admission control, independent of order and wallet limits."""

    def __init__(self, capacity: int = 2):
        self.capacity = capacity
        self.limiter = RateLimiter(rate=0.5, burst=4)
        self.pending: dict[UUID, asyncio.Task] = {}

    async def submit(self, owner: UUID, job, *args):
        if owner in self.pending or len(self.pending) >= self.capacity or not self.limiter.allow(owner):
            raise APIError("rate_limited", "Please wait before running another job", 429)
        task = asyncio.create_task(job(*args))
        self.pending[owner] = task

        def release(done: asyncio.Task):
            self.pending.pop(owner)
            if not done.cancelled():
                done.exception()  # Observe errors even after the HTTP client disconnects.

        # A cancelled HTTP request cannot stop a running thread. Hold its slot
        # through completion so disconnects cannot bypass the worker bound.
        task.add_done_callback(release)
        return await asyncio.shield(task)

    async def drain(self):
        await asyncio.gather(*self.pending.values(), return_exceptions=True)


class Workshop(BoundedJobs):
    def __init__(self):
        super().__init__()
        self.previews = RateLimiter(rate=5, burst=15)

    async def preview(self, owner: UUID, tape: Tape, intent: dict, end: int) -> dict:
        # Applying a scan result runs a fresh preview. Neither operation should
        # consume a token needed to cancel an order or reduce a position.
        if not self.previews.allow(owner):
            raise APIError("rate_limited", "Please wait before backtesting again", 429)
        return await strategies.backtest(tape, intent, end)

    async def run(self, owner: UUID, tape: Tape, intent: dict, end: int) -> dict:
        return await self.submit(owner, scan, tape, intent, end)
