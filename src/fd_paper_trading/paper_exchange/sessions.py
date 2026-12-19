"""Session labels are exchange trading dates. All timestamps are UTC seconds."""

from bisect import bisect_right
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache

import pandas_market_calendars as calendars

from .catalogue import PAIRS, Pair

_CALENDARS = {"stock": "NASDAQ", "forex": "FOREX", "commodities": "CMEGlobex_EnergyAndMetals"}


@lru_cache(maxsize=128)
def _schedule(name: str, year: int):
    # Pad the label range for overnight opens, holidays and early closes across New Year.
    days = calendars.get_calendar(name).schedule(
        date(year, 1, 1) - timedelta(days=14), date(year, 12, 31) + timedelta(days=14)
    )
    return (
        frozenset(days.index.date),
        tuple(int(t.timestamp()) for t in days.market_open),
        tuple(int(t.timestamp()) for t in days.market_close),
    )


def warm_sessions(now: int) -> None:
    """Called in a worker before publishing data. Include the year boundary."""
    for ts in (now - 86400, now + 86400):
        for name in _CALENDARS.values():
            _schedule(name, datetime.fromtimestamp(ts, UTC).year)


def has_trading_day(pair: Pair, day: date) -> bool:
    """True for an exchange session label, including sessions opening the prior evening."""
    if pair.symbol == "XGUSD":
        return False
    return pair.category == "crypto" or day in _schedule(_CALENDARS[pair.category], day.year)[0]


@lru_cache(maxsize=128)
def _session(calendar: str, ts: int) -> dict:
    if calendar in ("24/7", "unavailable"):
        return dict(calendar=calendar, open=calendar == "24/7", close=None, next_open=None)
    _, opens, closes = _schedule(calendar, datetime.fromtimestamp(ts, UTC).year)
    i = bisect_right(opens, ts)
    active = i > 0 and ts < closes[i - 1]
    # FX has consecutive daily labels but no interruption until the weekend.
    while active and closes[i - 1] == opens[i]:
        i += 1
    return dict(calendar=calendar, open=active, close=closes[i - 1] if active else None,
                next_open=opens[i])


def public_session(symbol: str, ts: int) -> dict:
    name = "unavailable" if symbol == "XGUSD" else _CALENDARS.get(PAIRS[symbol].category, "24/7")
    return _session(name, ts)
