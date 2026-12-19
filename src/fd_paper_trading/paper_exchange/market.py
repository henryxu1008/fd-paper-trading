"""One reproducible stream for charts, trades, depth and matching.

Price and volume use integer ticks on the tape. The seeded daily bridges let a
restarted process replay the first crossing, including events between polls.
Only simulated liquidity is shown. No HTTP client, exchange key or live feed.
"""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from functools import lru_cache

import numpy as np

from ..marketdata.provider import Quote
from .catalogue import DAY, PAIRS, TICK, TIMEFRAMES, Pair

_PER_DAY = DAY // TICK
_LOTS = 1_000_000


def _rng(pair: Pair, day: int, stream: int):
    seed = int.from_bytes(pair.symbol.encode("ascii"), "big")
    # The first UTC day of replay still needs a pre-epoch opening boundary.
    # Keep the existing seeds for nonnegative dates.
    return np.random.Generator(np.random.PCG64([seed, day % (1 << 64), stream]))


def _boundary(pair: Pair, day: int) -> float:
    return float(_rng(pair, day, 0).uniform(-1.4, 1.4)) * pair.volatility


@lru_cache(maxsize=80)
def _day(pair: Pair, day: int) -> tuple[np.ndarray, np.ndarray]:
    """Generate a UTC session, independent of request order or viewport."""
    rng = _rng(pair, day, 1)
    previous = pair.last_tick(day * DAY - TICK) // DAY
    start, end = _boundary(pair, previous), _boundary(pair, day)
    walk = np.cumsum(rng.standard_normal(_PER_DAY)) * (pair.volatility / _PER_DAY**0.5)
    walk += np.linspace(start, end - walk[-1], _PER_DAY)
    ticks = np.rint(np.exp(walk) * float(pair.anchor) * 10**pair.precision).astype(np.int64)
    # Sizes on the simulated trade tape are measured in millionths of a base unit.
    sizes = rng.lognormal(0, 0.95, _PER_DAY) * (450 * _LOTS / float(pair.anchor))
    quantities = np.maximum(1, sizes.astype(np.int64))
    ticks.flags.writeable = quantities.flags.writeable = False
    return ticks, quantities


def _slices(pair: Pair, start: int, end: int):
    """Yield only the tradable part of the inclusive time range."""
    for day in range(start // DAY, end // DAY + 1):
        origin = day * DAY
        if not pair.is_open(origin):
            continue
        lo = max(0, (start - origin + TICK - 1) // TICK)
        hi = min(_PER_DAY, (end - origin) // TICK + 1)
        if lo < hi:
            prices, sizes = _day(pair, day)
            yield origin + lo * TICK, prices[lo:hi], sizes[lo:hi]


def price_at(pair: Pair, ts: int) -> Decimal:
    day, seconds = divmod(pair.last_tick(ts), DAY)
    return pair.price(_day(pair, day)[0][seconds // TICK])


def quote_at(pair: Pair, ts: int) -> Quote:
    mark = price_at(pair, ts)
    half = pair.price(pair.spread_ticks)
    return Quote(pair.symbol, mark - half, mark + half, pair.last_tick(ts))


def first_crossing(
    pair: Pair, after: int, until: int, threshold: Decimal, *, below: bool,
) -> int | None:
    """First mark <= or >= threshold, excluding the already processed tick."""
    rounding = ROUND_FLOOR if below else ROUND_CEILING
    edge = int((threshold / pair.price_step).to_integral_value(rounding=rounding))
    for ts, prices, _ in _slices(pair, after + 1, until):
        crosses = prices <= edge if below else prices >= edge
        if crosses.any():
            return ts + int(crosses.argmax()) * TICK
    return None


def _aggregate(prices: np.ndarray, sizes: np.ndarray, width: int) -> np.ndarray:
    indices = np.arange(0, len(prices), width)
    return np.column_stack((
        prices[indices], np.maximum.reduceat(prices, indices), np.minimum.reduceat(prices, indices),
        prices[np.minimum(indices + width, len(prices)) - 1], np.add.reduceat(sizes, indices),
    ))


@lru_cache(maxsize=2048)
def _archive(pair: Pair, day: int, seconds: int) -> np.ndarray:
    return _aggregate(*_day(pair, day), seconds // TICK)


def candles(pair: Pair, ts: int, timeframe: str, limit: int) -> list[dict]:
    """Aggregate exactly the observed trades, never future ticks in a partial bar."""
    step = TIMEFRAMES[timeframe]
    day, second = divmod(pair.last_tick(ts), DAY)
    end = second // TICK + 1
    prices, sizes = _day(pair, day)
    rows = _aggregate(prices[:end], sizes[:end], step // TICK)
    result = []
    while True:
        for index in range(len(rows) - 1, -1, -1):
            opened, high, low, close, volume = rows[index]
            result.append({
                "time": day * DAY + index * step,
                "open": str(pair.price(opened)), "high": str(pair.price(high)),
                "low": str(pair.price(low)), "close": str(pair.price(close)),
                "volume": int(volume) / _LOTS,
            })
            if len(result) == limit:
                return result[::-1]
        day = pair.last_tick(day * DAY - TICK) // DAY
        rows = _archive(pair, day, step)


def _teaching_session(pair: Pair, ts: int) -> dict:
    if pair.category == "crypto":
        return dict(calendar="24/7", open=True, next_open=None, close=None)
    monday = (ts // DAY - (ts // DAY + 3) % 7) * DAY
    active = pair.is_open(ts)
    return dict(calendar="teaching_utc", open=active, next_open=monday + 7 * DAY,
                close=monday + 5 * DAY if active else None)


def _summary(pair: Pair, ts: int) -> dict:
    observed = pair.last_tick(ts)
    mark = price_at(pair, observed)
    # The comparison uses the same UTC time on the previous trading day.
    prior = observed - DAY
    while not pair.is_open(prior):
        prior -= DAY
    reference = price_at(pair, prior)
    slices = list(_slices(pair, prior + TICK, observed))
    high = max(prices.max() for _, prices, _ in slices)
    low = min(prices.min() for _, prices, _ in slices)
    volume = sum(int(sizes.sum()) for _, _, sizes in slices)
    quote = quote_at(pair, observed)
    session = _teaching_session(pair, ts)
    return {
        "symbol": pair.symbol, "base": pair.base, "quote": pair.quote,
        "category": pair.category, "name": pair.name, "name_zh": pair.name_zh,
        "precision": pair.precision, "unit": pair.unit, "quote_per_usdt": str(pair.quote_per_usdt),
        "open": session["open"], "observed_at": observed, "session": session,
        "quality": "ok" if session["open"] else "closed", "age_seconds": ts - observed,
        "last_price": str(mark), "mark_price": str(mark), "index_price": None, "index_source": None,
        "comparison_price": None, "comparison_at": None, "deviation_pct": None,
        "price": str(mark), "bid": str(quote.bid), "ask": str(quote.ask),
        "change": str(mark - reference), "change_pct": round(float((mark / reference - 1) * 100), 3),
        "high": str(pair.price(high)), "low": str(pair.price(low)), "volume": volume / _LOTS,
    }


@lru_cache(maxsize=3)
def summaries(ts: int) -> list[dict]:
    return [_summary(pair, ts) for pair in PAIRS.values()]


def _book(pair: Pair, ts: int, mark: Decimal | None = None) -> dict:
    if mark is None:
        mark = price_at(pair, ts)
    sizes = _rng(pair, ts, 2).lognormal(0, 1.15, (2, 12)) * (2_000 * float(pair.quote_per_usdt) / float(mark))
    result = {}
    for i, (name, direction) in enumerate((("asks", 1), ("bids", -1))):
        total = 0
        rows = []
        for level, size in enumerate(sizes[i]):
            offset = pair.spread_ticks + level * max(1, pair.spread_ticks // 2)
            price = mark + direction * pair.price(offset)
            quantity = max(1, round(float(size) * _LOTS))
            total += quantity
            rows.append({"price": str(price), "quantity": quantity / _LOTS, "total": total / _LOTS})
        result[name] = rows
    return result


def _trades(pair: Pair, ts: int) -> list[dict]:
    result = []
    while len(result) < 30:
        ts = pair.last_tick(ts)
        prices, sizes = _day(pair, ts // DAY)
        index = ts % DAY // TICK
        previous = pair.price(prices[index - 1]) if index else price_at(pair, ts - TICK)
        price = pair.price(prices[index])
        result.append({
            "time": ts, "price": str(price), "quantity": int(sizes[index]) / _LOTS,
            "side": "BUY" if price >= previous else "SELL",
        })
        ts -= TICK
    return result


def snapshot(ts: int, pair: Pair | None = None, timeframe: str = "1m", limit: int = 240) -> dict:
    ts -= ts % TICK
    data = {"time": ts, "source": "local_synthetic", "markets": summaries(ts)}
    if pair:
        observed = pair.last_tick(ts)
        data["detail"] = {
            "symbol": pair.symbol, "timeframe": timeframe,
            "candles": candles(pair, observed, timeframe, limit),
            "book": _book(pair, observed), "trades": _trades(pair, observed),
        }
    return data
