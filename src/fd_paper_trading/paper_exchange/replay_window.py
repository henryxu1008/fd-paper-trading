"""Bounded, timestamp-aligned pages and per-order cursors for recorded quotes."""

from bisect import bisect_right
from contextlib import aclosing
from operator import attrgetter

from .tape import SYNTHETIC, Frame, Tape

PAGE_SIZE = 512
_time = attrgetter("at")


class ReplayWindow:
    """Consume each order's history once. Pool liquidations can invalidate a queued future event."""

    def __init__(self, frames: dict[str, list[Frame]]):
        self.frames = frames
        self.positions = {}

    def after(self, trade):
        rows = self.frames.get(trade.symbol, ())
        position = self.positions.get(trade.id)
        # Reposition on a new lot or when the pool rewinds the order to an
        # earlier breach. Do not skip a pending exit between those timestamps.
        start = position[1] if position and position[0] == trade.checked_at else bisect_right(
            rows, trade.checked_at, key=_time,
        )
        for index in range(start, len(rows)):
            frame = rows[index]
            self.positions[trade.id] = frame.at, index + 1
            yield frame


async def windows(tape: Tape, session, trades, latest, now):
    """Preserve the same global event order, including all symbols sharing a funding tick."""
    if tape is SYNTHETIC or not trades:
        yield now, ReplayWindow({})
        return
    starts = {}
    for trade in trades:
        starts[trade.symbol] = min(starts.get(trade.symbol, trade.checked_at), trade.checked_at)
    bounds = {symbol: (start, latest[symbol].at) for symbol, start in starts.items()
              if start < latest[symbol].at}
    # Short histories and in-memory tapes keep the inexpensive per-symbol reads.
    stream = getattr(tape, "replay_pages", None)
    if stream and sum(end - start for start, end in bounds.values()) > PAGE_SIZE:
        async with aclosing(stream(session, bounds, now, PAGE_SIZE)) as pages:
            async for end, frames in pages:
                yield end, ReplayWindow(frames)
        return
    yield now, ReplayWindow({
        symbol: await tape.replay(session, symbol, start, end)
        for symbol, (start, end) in bounds.items()
    })
