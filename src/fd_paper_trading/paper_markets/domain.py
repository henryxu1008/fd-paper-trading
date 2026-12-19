"""Deterministic fixture quotes and one UTC minute series for local exercises."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

BTC = "BTC-USDT"
XAU = "XAU-USD"
MARKS = {"RESET": Decimal("50000.00"), "UP": Decimal("62000.00"), "DOWN": Decimal("38000.00")}
TIMEFRAMES = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
MAX_AGE_SECONDS = 300


def utcnow() -> datetime:
    return datetime.now(UTC)


def quote_state(observed_at: int | None, now: int) -> str:
    if observed_at is None or observed_at > now:
        return "unavailable"
    return "stale" if now - observed_at > MAX_AGE_SECONDS else "fresh"


def gold_is_open(ts: int) -> bool:
    # A declared teaching calendar, not an exchange/holiday calendar.
    current = datetime.fromtimestamp(ts, UTC)
    return current.weekday() < 5 and current.hour < 21


def gold_last_minute(ts: int) -> int:
    current = datetime.fromtimestamp(ts - ts % 60, UTC)
    while current.weekday() >= 5:
        current -= timedelta(days=1)
        current = current.replace(hour=20, minute=59)
    if current.hour >= 21:
        current = current.replace(hour=20, minute=59)
    return int(current.timestamp())


def fixture_cents(symbol: str, minute: int) -> int:
    """A reproducible archive specimen, never a price for a real asset."""
    basis = 5_000_000 if symbol == BTC else 240_000
    sequence = minute // 60
    # A stepped periodic curve with a slower drift, independent of viewport.
    return basis + (abs(sequence % 257 - 128) - 64) * (290 if symbol == BTC else 7) + (
        abs(sequence % 7229 - 3614) - 1807
    ) * (23 if symbol == BTC else 2)


def decimal_cents(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def money(value: Decimal) -> str:
    return format(value, ".2f")


@dataclass(frozen=True)
class Tick:
    observed_at: int
    price_cents: int
    scenario: str


def _minute_fixture(symbol: str, ts: int) -> tuple[int, int, int, int, int]:
    close = fixture_cents(symbol, ts)
    before = gold_last_minute(ts - 60) if symbol == XAU else ts - 60
    opened = fixture_cents(symbol, before)
    wick = 150 if symbol == BTC else 9
    return opened, max(opened, close) + wick, min(opened, close) - wick, close, (ts // 60) % 73 + 1


def aggregate_bars(
    symbol: str,
    timeframe: str,
    limit: int,
    start: int,
    latest: int,
    ticks: tuple[Tick, ...] = (),
    carry: Tick | None = None,
) -> list[dict]:
    """Build the same minute specimens then aggregate regardless of requested interval.

    The BTC fixture covers only the archive before the first exercise tick.
    Thereafter minutes carry the last issued exercise price with zero volume.
    Each received exercise tick updates that same minute's OHLC.
    """
    step = TIMEFRAMES[timeframe]
    bars: list[dict] = []
    values: tuple[int, int, int, int, int] | None = None
    bucket = start
    current = carry.price_cents if carry else None
    index = 0
    for ts in range(start, latest - latest % 60 + 1, 60):
        if symbol == XAU and not gold_is_open(ts):
            continue
        if symbol == BTC and (current is not None or (index < len(ticks) and ticks[index].observed_at < ts + 60)):
            opened = current if current is not None else fixture_cents(BTC, ts - 60)
            high, low, closed = opened, opened, opened
            while index < len(ticks) and ticks[index].observed_at < ts + 60:
                closed = ticks[index].price_cents
                high, low = max(high, closed), min(low, closed)
                current = closed
                index += 1
            minute = (opened, high, low, closed, 0)
        else:
            minute = _minute_fixture(symbol, ts)

        aligned = ts - ts % step
        if values is not None and aligned != bucket:
            bars.append(_bar(bucket, values))
            values = None
        bucket = aligned
        if values is None:
            values = minute
        else:
            values = (
                values[0], max(values[1], minute[1]), min(values[2], minute[2]),
                minute[3], values[4] + minute[4],
            )
    if values is not None:
        bars.append(_bar(bucket, values))
    return bars[-limit:]


def _bar(ts: int, values: tuple[int, int, int, int, int]) -> dict:
    opened, high, low, close, volume = values
    return {
        "ts": ts, "open": money(decimal_cents(opened)), "high": money(decimal_cents(high)),
        "low": money(decimal_cents(low)), "close": money(decimal_cents(close)), "volume": str(volume),
    }


def lookback_start(symbol: str, timeframe: str, limit: int, latest: int) -> int:
    step = TIMEFRAMES[timeframe]
    bucket = latest - latest % step
    if symbol == BTC:
        return bucket - (limit - 1) * step
    # Skip closed buckets when allocating the lookback. The interval sizes all
    # divide a UTC hour/day, so every returned bucket has an open minute.
    for _ in range(limit - 1):
        minute = gold_last_minute(bucket - 60)
        bucket = minute - minute % step
    return bucket
