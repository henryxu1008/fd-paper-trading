"""Common read-only market boundary. Execution can only see published observations."""

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from ..errors import APIError
from ..marketdata.provider import Quote
from . import market
from .catalogue import PAIRS, TICK, Pair

TRIAL_QUOTES = "trial_quotes"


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

    def require(self, now: int) -> "Frame":
        if not self.usable(now):
            raise APIError("feed_stale", "No fresh executable depth. Cancellation remains available.", 409)
        return self

    def _valid_mark(self) -> bool:
        return self.mark.is_finite() and 0 < self.mark < 10**12

    def checked_mark(self) -> Decimal:
        """A delayed observation may indicate value. An invalid mark cannot."""
        if not self._valid_mark():
            raise APIError("feed_stale", "No valid mark for this position", 409)
        return self.mark

    def usable(self, now: int) -> bool:
        bid, ask = self.quote.bid, self.quote.ask
        return (self.tradable and self.at <= now and self._valid_mark() and bid.is_finite() and ask.is_finite()
                and 0 < bid < ask)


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


def source_for(tape: Tape, symbol: str) -> str:
    """Preserve the legacy ledger identity and pin new trial receipts to their feed."""
    return tape.source_for(symbol) if tape.name == TRIAL_QUOTES else tape.name


def session_open(tape: Tape, pair: Pair, ts: int) -> bool:
    if tape.name in ("public", TRIAL_QUOTES):
        from .sessions import public_session

        return public_session(pair.symbol, ts)["open"]
    return pair.is_open(ts)


@lru_cache(maxsize=128)
def _synthetic_depth(pair: Pair, tick: int):
    """One deterministic computation per instrument and observed trading tick."""
    mark = market.price_at(pair, tick)
    return mark, market.quote_at(pair, tick), market._book(pair, tick, mark)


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
        mark, quote, source = _synthetic_depth(pair, pair.last_tick(at))
        # Neither mutable level maps nor lists may escape the cache. A weekend
        # publication keeps its own timestamp even when the depth tick repeats.
        book = {side: [level.copy() for level in rows] for side, rows in source.items()}
        return Frame(at, mark, quote, book, self.name)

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
