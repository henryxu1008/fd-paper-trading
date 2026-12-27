"""Common read-only market boundary. Execution can only see published observations."""

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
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
    quote: Quote                  # ts_event is the depth event time, 0 when unknown
    book: dict
    source: str
    tradable: bool = True
    depth_received_at: int | None = None
    depth_clock: str | None = None

    @property
    def depth_at(self) -> int:
        # Synthetic frames continue to publish the last trading tick over
        # a break. Public publications already deduplicate depth serials.
        return self.quote.ts_event if self.source == SyntheticTape.name else self.at

    def require(self) -> "Frame":
        if not self.tradable:
            raise APIError("feed_stale", "No fresh executable depth. Cancellation remains available.", 409)
        return self


def close_wait(frame: Frame, end: int) -> str | None:
    """A late arrival cannot prove its depth was produced after the close."""
    if frame.at < end:
        return "PRE_CLOSE_SAMPLE"
    if frame.quote.ts_event <= 0:
        return "UNKNOWN_DEPTH_TIME"
    if frame.quote.ts_event < end:
        return "PRE_CLOSE_DEPTH"
    return None


def after_close(frame: Frame, end: int) -> bool:
    return close_wait(frame, end) is None


class Tape(Protocol):
    name: str
    tick: int

    def frame(self, symbol: str, now: int) -> Frame: ...
    def completed(self, symbol: str, end: int, limit: int) -> list[dict]: ...
    async def snapshot(self, now: int, pair: Pair | None, timeframe: str, limit: int) -> dict: ...
    async def replay(self, session: AsyncSession, symbol: str, after: int, until: int) -> list[Frame]: ...


def session_open(tape: Tape, pair: Pair, ts: int) -> bool:
    if tape.name == "public":
        from .sessions import public_session

        return public_session(pair.symbol, ts)["open"]
    return pair.is_open(ts)


class SyntheticTape:
    """Keep the original 2-second grid and deterministic crossing history intact."""

    name = "local_synthetic"
    tick = TICK

    @lru_cache(maxsize=24)
    def completed(self, symbol: str, end: int, limit: int) -> list[dict]:
        return market.candles(PAIRS[symbol], end - TICK, "4h", limit)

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
