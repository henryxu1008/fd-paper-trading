"""Publish only committed snapshots. Disconnected intervals never acquire invented prices."""

import asyncio
import logging
from decimal import Decimal

import httpx
from sqlalchemy import delete, func, select

from ..api.errors import APIError
from ..marketdata.provider import Quote
from .catalogue import PAIRS, TIMEFRAMES
from .models import PriceAlert, RecordedQuote, Trade
from .public_data import CRYPTO, REFERENCES, PublicData
from .rules import number
from .tape import Frame

log = logging.getLogger(__name__)


def executable(symbol: str, data: dict, now: int) -> bool:
    if symbol in CRYPTO:
        return 0 <= now - data["received_at"] <= 5
    return PAIRS[symbol].is_open(now) and 0 <= now - data["observed_at"] <= 180


def unpack(symbol: str, at: int, data: dict, tradable: bool) -> Frame:
    book = data["book"]
    quote = Quote(symbol, Decimal(book["bids"][0]["price"]), Decimal(book["asks"][0]["price"]),
                  data["observed_at"])
    return Frame(at, Decimal(data["price"]), quote, book, data["source"], tradable)


class RecordedTape:
    name = "public"
    tick = 1

    def completed(self, symbol: str, end: int, limit: int) -> list[dict]:
        rows = self.data.candles(PAIRS[symbol], "4h", 300)
        if self.data.closed.get((symbol, "4h"), 0) < end - TIMEFRAMES["4h"]:
            return []
        return [r for r in rows if r["time"] < end][-limit:]

    def __init__(self):
        self.data = PublicData()
        self.latest = {}
        self.tasks = []
        self.ready = set()

    async def start(self, app):
        factory = app.state.db.session_factory
        async with factory() as session:
            # Restore marks for valuation, never treat a pre-restart quote as executable.
            rows = await session.scalars(select(RecordedQuote).distinct(RecordedQuote.symbol)
                                         .order_by(RecordedQuote.symbol, RecordedQuote.at.desc()))
            self.latest = {row.symbol: (row.at, row.data) for row in rows}
        self.data.client = httpx.AsyncClient(timeout=6)
        self.tasks = [asyncio.create_task(coro) for coro in (
            self.data.stream(), self.data.references_loop(), self._publish(app),
        )]

    async def stop(self):
        tasks = [*self.tasks, *self.data.loading.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.data.client:
            await self.data.client.aclose()

    async def _publish(self, app):
        previous = 0
        while True:
            now = app.state.exchange_clock()
            if now > previous:
                try:
                    async with app.state.db.session_factory() as session:
                        await self.record(session, now, previous // 60 != now // 60)
                    previous = now
                except Exception:
                    log.exception("Could not commit market data")
            await asyncio.sleep(0.2)

    async def record(self, session, now: int, cleanup=False):
        updates = {}
        for symbol, data in self.data.observations(now):
            old = self.latest.get(symbol)
            if old and (old[0] >= now or data["serial"] <= old[1]["serial"]):
                continue
            # Closed reference bars may be shown, but must never trigger orders.
            data["executable"] = executable(symbol, data, now)
            updates[symbol] = now, data
            session.add(RecordedQuote(symbol=symbol, at=now, data=data))
        if cleanup:
            # Keep the latest mark, the replay window, and any backlog owed to a wallet.
            for symbol, (at, _) in self.latest.items():
                oldest = (select(func.min(Trade.checked_at))
                          .where(Trade.symbol == symbol, Trade.status.in_(("PENDING", "ACTIVE"))).scalar_subquery())
                alert = (select(func.min(PriceAlert.checked_at))
                         .where(PriceAlert.symbol == symbol).scalar_subquery())
                await session.execute(delete(RecordedQuote).where(
                    RecordedQuote.symbol == symbol,
                    RecordedQuote.at < func.least(min(at, now - 900), oldest, alert),
                ).execution_options(synchronize_session=False))
        await session.commit()
        self.latest.update(updates)
        self.ready.update(updates)

    def frame(self, symbol: str, now: int) -> Frame:
        if symbol not in self.latest:
            raise APIError("feed_stale", "Waiting for public data", 409)
        at, data = self.latest[symbol]
        fresh = symbol in self.ready and data["executable"] and executable(symbol, data, now)
        return unpack(symbol, at, data, fresh)

    async def replay(self, session, symbol, after, until):
        rows = await session.scalars(select(RecordedQuote).where(
            RecordedQuote.symbol == symbol, RecordedQuote.at > after, RecordedQuote.at <= until,
        ).order_by(RecordedQuote.at))
        return [unpack(symbol, row.at, row.data, True) for row in rows if row.data["executable"]]

    def _summary(self, pair, now: int):
        symbol = pair.symbol
        info = dict(symbol=symbol, base=pair.base, quote=pair.quote, category=pair.category,
                    name=pair.name, name_zh=pair.name_zh, unit=pair.unit, precision=pair.precision,
                    quote_per_usdt=number(pair.quote_per_usdt), reference=REFERENCES.get(symbol))
        if symbol not in self.latest:
            return dict(info, source="unavailable" if symbol == "XGUSD" else "waiting", open=False,
                        observed_at=0, price="0", ask="0", bid="0", high="0", low="0", volume=0,
                        change="0", change_pct=0)
        ts, row = self.latest[symbol]
        frame = self.frame(symbol, now)
        change = frame.mark - Decimal(row["open_price"])
        return dict(info, source=frame.source, observed_at=frame.quote.ts_event, sample=ts, transport=row.get("transport"),
                    price=number(frame.mark), bid=number(frame.quote.bid), ask=number(frame.quote.ask),
                    open=frame.tradable, high=row["high"], low=row["low"], volume=row["volume"],
                    change=number(change), change_pct=round(float(100 * change / Decimal(row["open_price"])), 3))

    async def snapshot(self, now, pair, timeframe, limit):
        bars = self.data.candles(pair, timeframe, limit) if pair else []
        result = {"time": now, "source": self.name, "markets": [self._summary(p, now) for p in PAIRS.values()]}
        if pair:
            symbol = pair.symbol
            trades = list(self.data.trades[symbol])
            book = {"asks": [], "bids": []}
            if symbol in self.latest:
                frame = self.frame(symbol, now)
                book = frame.book
                if symbol in CRYPTO:
                    # Keep the unfinished candle on exactly the sampled mark. The REST
                    # seed can lag the stream across an interval boundary.
                    step = TIMEFRAMES[timeframe]
                    end = frame.quote.ts_event // step * step
                    bars = [b for b in bars if b["time"] <= end]
                    mark = number(frame.mark)
                    if not bars or bars[-1]["time"] < end:
                        bars.append(dict(time=end, open=mark, high=mark, low=mark, close=mark, volume=0))
                    last = bars[-1]
                    bars[-1] = dict(last, close=mark, high=number(max(Decimal(last["high"]), frame.mark)),
                                    low=number(min(Decimal(last["low"]), frame.mark)))
            result["detail"] = dict(symbol=symbol, timeframe=timeframe, candles=bars[-limit:], book=book, trades=trades)
        return result
