"""Daily price fixtures use the same UTC Unix-second contract as marketdata.Bar."""
import calendar
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal

from fd_paper_trading.marketdata.provider import Bar


def daily_bars(
    prices: Iterable[int | float | str | Decimal], start: date = date(2026, 1, 1), *, volume: int = 1000,
) -> list[Bar]:
    bars = []
    for offset, value in enumerate(prices):
        day = start + timedelta(days=offset)
        px = Decimal(str(value))
        bars.append(Bar(ts=calendar.timegm(day.timetuple()), open=px, high=px, low=px, close=px,
                        volume=Decimal(volume)))
    return bars
