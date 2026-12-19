"""Common read-only market boundary. Execution can only see published observations."""

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from ..api.errors import APIError
from ..marketdata.provider import Quote
from . import market
from .catalogue import PAIRS, TICK, Pair


@dataclass(frozen=True)
class Frame:
    at: int                       # local publication time
    mark: Decimal
    quote: Quote                  # observed_at is the time at the source
    book: dict
    source: str
    tradable: bool = True

    def require(self) -> "Frame":
        if not self.tradable:
            raise APIError("feed_stale", "No fresh executable depth. Cancellation remains available.", 409)
        return self


class Tape(Protocol):
    name: str
    tick: int

    def frame(self, symbol: str, now: int) -> Frame: ...
    async def snapshot(self, now: int, pair: Pair | None, timeframe: str, limit: int) -> dict: ...
    async def replay(self, session: AsyncSession, symbol: str, after: int, until: int) -> list[Frame]: ...


class SyntheticTape:
    """Keep the original 2-second grid and deterministic crossing history intact."""

    name = "local_synthetic"
    tick = TICK

    def frame(self, symbol: str, now: int) -> Frame:
        pair = PAIRS[symbol]
        at = now - now % TICK
        return Frame(at, market.price_at(pair, at), market.quote_at(pair, at),
                     market._book(pair, pair.last_tick(at)), self.name)

    async def snapshot(self, now, pair, timeframe, limit):
        return await asyncio.to_thread(market.snapshot, now, pair, timeframe, limit)

    async def replay(self, session, symbol, after, until):
        # Short display windows only. Settlement uses the indexed crossing scan.
        start = after - after % TICK + TICK
        return await asyncio.to_thread(
            lambda: [self.frame(symbol, ts) for ts in range(start, until + 1, TICK)
                     if PAIRS[symbol].is_open(ts)]
        )


SYNTHETIC = SyntheticTape()
