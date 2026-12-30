"""Display-only 24h windows over validated, closed reference candles.

No quote, order or replay ever depends on these aggregates. Compute on cache
fill, not per subscriber or per tick. Never promote a cached partial candle
to a close simply because wall time advanced.
"""

import math
from dataclasses import dataclass
from decimal import Decimal

from .catalogue import DAY, TIMEFRAMES
from .rules import number

INTERVAL = "15m"
STEP = TIMEFRAMES[INTERVAL]
COUNT = DAY // STEP
# One pass through the reader's shared 3-second history budget takes ~40s.
GRACE = 90
EMPTY = dict(high=None, low=None, volume=None, change=None, change_pct=None)


@dataclass(frozen=True, slots=True)
class DayWindow:
    end: int
    count: int
    values: dict | None

    @classmethod
    def from_bars(cls, bars: list[dict], requested: int):
        # Use the request start, not response time. A request crossing a bar
        # boundary may still contain the previous, unfinished candle.
        end = requested - requested % STEP
        rows = [b for b in bars if end - DAY <= b["time"] < end]
        if len(rows) != COUNT or any(b["time"] != end - DAY + i * STEP for i, b in enumerate(rows)):
            return cls(end, len(rows), None)
        opening = Decimal(rows[0]["open"])
        change = Decimal(rows[-1]["close"]) - opening
        # Some reference prices have no trade volume. A genuine zero is valid.
        volumes = [bar["volume"] for bar in rows if bar["volume"] is not None]
        volume = math.fsum(volumes) if len(volumes) == COUNT else None
        return cls(end, COUNT, dict(
            high=number(max(Decimal(b["high"]) for b in rows)),
            low=number(min(Decimal(b["low"]) for b in rows)),
            volume=volume, change=number(change),
            change_pct=round(float(100 * change / opening), 3),
        ))


def reference_stats(window: DayWindow | None, now: int) -> dict:
    info = dict(interval=INTERVAL, expected=COUNT)
    if window is None or window.end > now:
        return dict(EMPTY, statistics=dict(info, status="waiting", count=0))
    if now - window.end >= STEP + GRACE:
        status = "delayed"
    elif window.values is None:
        status = "gap"
    else:
        status = "ready"
    values = window.values if status == "ready" else EMPTY
    return dict(values, statistics=dict(info, status=status, count=window.count, through=window.end))
