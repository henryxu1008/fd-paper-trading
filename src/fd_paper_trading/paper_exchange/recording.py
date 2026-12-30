"""Publish only committed snapshots. Disconnected intervals never acquire invented prices."""

import asyncio
import logging
from decimal import Decimal

import httpx
from sqlalchemy import delete, func, or_, select

from ..errors import APIError
from ..marketdata.provider import Quote
from .catalogue import PAIRS, TIMEFRAMES
from .models import PriceAlert, RecordedQuote, Trade
from .public_data import CRYPTO, REFERENCES, PublicData, ReferenceProvider
from .rules import number
from .sessions import public_session, warm_sessions
from .tape import Frame

log = logging.getLogger(__name__)
RETENTION_SECONDS = 900


def executable(symbol: str, data: dict, now: int) -> bool:
    if symbol in CRYPTO:
        ts = data.get("received_at")
        return data["source"] == "binance_spot" and type(ts) is int and 0 <= now - ts <= 5
    ts = data.get("observed_at")
    return (type(ts) is int and 0 <= now - ts <= 180 and public_session(symbol, now)["open"]
            and public_session(symbol, ts)["open"])


def depth_event(symbol: str, data: dict) -> int:
    # Legacy crypto rows only recorded a clock-adjusted receipt. They can
    # still replay manual fills, but cannot authorize a closed-bar decision.
    if data.get("simulated_depth"):
        return 0
    if symbol not in CRYPTO:
        return data["observed_at"]
    event = data.get("depth_event_ms")
    return event // 1000 if type(event) is int and event > 0 else 0


def unpack(symbol: str, at: int, data: dict, tradable: bool) -> Frame:
    book = data["book"]
    event = depth_event(symbol, data)
    received = data.get("depth_received_ms")
    quote = Quote(symbol, Decimal(book["bids"][0]["price"]), Decimal(book["asks"][0]["price"]), event)
    return Frame(at, Decimal(data["price"]), quote, book, data["source"], tradable,
                 received // 1000 if received is not None else None, data.get("depth_clock"))


class RecordedTape:
    name = "public"
    tick = 1
    trust_env = True
    align_unfinished_candle = True
    _eligible = staticmethod(executable)

    def completed(self, symbol: str, end: int, limit: int) -> list[dict]:
        rows = self.data.candles(PAIRS[symbol], "4h", 300)
        if self.data.closed.get((symbol, "4h"), 0) < end - TIMEFRAMES["4h"]:
            return []
        return [r for r in rows if r["time"] < end][-limit:]

    def __init__(self, reference_provider: ReferenceProvider | None = None, *, data: PublicData | None = None):
        self.data = data if data is not None else PublicData(reference_provider)
        self.latest = {}
        self.stream_task = None
        self.ready = set()
        self.revision = 0

    def replayable(self, symbol: str, at: int, data: dict) -> bool:
        """Evaluate the committed decision at publication, never on today's socket."""
        return data.get("executable") is True and self._eligible(symbol, data, at)

    def _connected(self, symbol, data):
        return symbol not in CRYPTO or data.get("connection") == self.data.connection

    def _observations(self, now):
        return self.data.observations(now)

    async def restore(self, app):
        self.ready.clear()
        factory = app.state.db.session_factory
        async with factory() as session:
            # Restore marks for valuation, never treat a pre-restart quote as executable.
            rows = await session.scalars(select(RecordedQuote).distinct(RecordedQuote.symbol)
                                         .order_by(RecordedQuote.symbol, RecordedQuote.at.desc()))
            self.latest = {row.symbol: (row.at, row.data) for row in rows}
        self.revision += 1

    async def start(self, app):
        await asyncio.to_thread(warm_sessions, app.state.exchange_clock())
        await self.restore(app)
        self.data.client = httpx.AsyncClient(timeout=6, trust_env=self.trust_env)
        self.stream_task = asyncio.create_task(self.data.stream(), name="exchange-stream")

    async def stop(self):
        tasks = [*self.data.loading.values()]
        if self.stream_task:
            tasks.append(self.stream_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.data.client:
            await self.data.client.aclose()

    async def publish(self, app, now):
        # The stream normally handles its own network reconnects. Recover
        # unexpected termination separately, without reusing a stale book.
        if self.stream_task and self.stream_task.done():
            if not self.stream_task.cancelled():
                log.error("Collector stopped", exc_info=self.stream_task.exception())
            self.data.disconnect()
            self.ready.clear()
            self.revision += 1
            self.stream_task = asyncio.create_task(self.data.stream(), name="exchange-stream")
            raise RuntimeError("Restarted market collector")
        async with app.state.db.session_factory() as session:
            return await self.record(session, now)

    async def record(self, session, now: int, cleanup=False):
        updates = {}
        for symbol, data in self._observations(now):
            old = self.latest.get(symbol)
            # Keep pending orders tied to their original venue and instrument across restarts.
            if old and (data["source"], data.get("reference")) != (old[1]["source"], old[1].get("reference")):
                self.data.anomalies.add(symbol)
                continue
            if old and (old[0] >= now or data["serial"] <= old[1]["serial"]):
                continue
            # Closed reference bars may be shown, but must never trigger orders.
            data["executable"] = self._eligible(symbol, data, now)
            updates[symbol] = now, data
            session.add(RecordedQuote(symbol=symbol, at=now, data=data))
        if cleanup:
            await self.prune(session, now)
        await session.commit()
        self.latest.update(updates)
        if updates:
            self.revision += 1
        self.ready.update(updates)
        self.data.anomalies.difference_update(updates)
        return len(updates)

    async def prune(self, session, now):
        # Keep the latest mark, the replay window, and any backlog owed to a wallet.
        for symbol, (at, _) in list(self.latest.items()):
            oldest = (select(func.min(Trade.checked_at))
                      .where(Trade.symbol == symbol, Trade.status.in_(("PENDING", "ACTIVE"))).scalar_subquery())
            alert = (select(func.min(PriceAlert.checked_at))
                     .where(PriceAlert.symbol == symbol).scalar_subquery())
            await session.execute(delete(RecordedQuote).where(
                RecordedQuote.symbol == symbol,
                RecordedQuote.at < func.least(min(at, now - RETENTION_SECONDS), oldest, alert),
            ).execution_options(synchronize_session=False))

    def _quality(self, symbol: str, data: dict, now: int) -> tuple[str, bool]:
        """Return trading status and whether the primary quote is fresh enough to compare."""
        # A commit may finish after its socket has failed. Never reactivate that book.
        current = (symbol in self.ready and data["executable"] and self._eligible(symbol, data, now)
                   and self._connected(symbol, data))
        if symbol in self.data.anomalies or (current and self.data.divergent(symbol, Decimal(data["price"]), now)):
            return "anomaly", current
        if current:
            return "ok", True
        return ("stale" if public_session(symbol, now)["open"] else "closed"), False

    def frame(self, symbol: str, now: int) -> Frame:
        if symbol not in self.latest:
            raise APIError("feed_stale", "Waiting for public data", 409)
        at, data = self.latest[symbol]
        quality, _ = self._quality(symbol, data, now)
        return unpack(symbol, at, data, quality == "ok")

    async def replay(self, session, symbol, after, until):
        rows = await session.scalars(select(RecordedQuote).where(
            RecordedQuote.symbol == symbol, RecordedQuote.at > after, RecordedQuote.at <= until,
        ).order_by(RecordedQuote.at))
        return [unpack(symbol, row.at, row.data, True) for row in rows
                if self.replayable(symbol, row.at, row.data)]

    async def replay_pages(self, session, bounds, now, size):
        """Read a single snapshot with a server cursor. Never split a publication tick."""
        query = select(RecordedQuote.symbol, RecordedQuote.at, RecordedQuote.data).where(or_(*(
            (RecordedQuote.symbol == symbol) & (RecordedQuote.at > after) & (RecordedQuote.at <= until)
            for symbol, (after, until) in bounds.items()
        ))).order_by(RecordedQuote.at, RecordedQuote.symbol)
        rows = await session.stream(query.execution_options(yield_per=size))
        frames, count, previous = {}, 0, None
        try:
            async for symbol, at, data in rows:
                if count >= size and at != previous:
                    yield previous, frames
                    frames, count = {}, 0
                if self.replayable(symbol, at, data):
                    frames.setdefault(symbol, []).append(unpack(symbol, at, data, True))
                    count += 1
                previous = at
            yield now, frames
        finally:
            await rows.close()

    def _summary(self, pair, now: int):
        symbol = pair.symbol
        session = public_session(symbol, now)
        compared_at, comparison = self.data.comparison(symbol, now)
        reference = self.data.reference_provider.tickers.get(symbol)
        info = dict(symbol=symbol, base=pair.base, quote=pair.quote, category=pair.category,
                    name=pair.name, name_zh=pair.name_zh, unit=pair.unit, precision=pair.precision,
                    quote_per_usdt=number(pair.quote_per_usdt), reference=reference, session=session,
                    comparison_at=compared_at, comparison_price=number(comparison), deviation_pct=None,
                    index_price=None, index_source=None, last_price=None, mark_price=None, age_seconds=None)
        if symbol not in self.latest:
            source = "waiting" if symbol in CRYPTO or (symbol in REFERENCES and reference) else "unavailable"
            return dict(info, source=source, quality="anomaly" if symbol in self.data.anomalies else source, open=False,
                        observed_at=0, price="0", ask="0", bid="0", high="0", low="0", volume=0,
                        change="0", change_pct=0)
        ts, row = self.latest[symbol]
        quality, current = self._quality(symbol, row, now)
        frame = unpack(symbol, ts, row, quality == "ok")
        age = now - row.get("received_at", row["observed_at"])
        info.update(reference=row.get("reference"), last_price=row.get("last_price", row["price"]),
                    mark_price=number(frame.mark), age_seconds=max(0, age), quality=quality)
        if comparison is not None and current:
            info["deviation_pct"] = round(float((comparison / frame.mark - 1) * 100), 4)
            if frame.tradable:
                info.update(index_price=number(((frame.mark + comparison) / 2).normalize()),
                            index_source="binance_okx")
        prior = Decimal(row["open_price"]) if row.get("open_price") else None
        change = frame.mark - prior if prior else None
        return dict(info, source=frame.source, observed_at=row["observed_at"], sample=ts, transport=row.get("transport"),
                    depth_event_at=frame.quote.ts_event or None, depth_received_at=frame.depth_received_at,
                    depth_clock=frame.depth_clock,
                    price=number(frame.mark), bid=number(frame.quote.bid), ask=number(frame.quote.ask),
                    open=frame.tradable, high=row.get("high"), low=row.get("low"), volume=row.get("volume"),
                    change=number(change), change_pct=round(float(100 * change / prior), 3) if prior else None)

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
                if symbol in CRYPTO and self.align_unfinished_candle:
                    # Keep the unfinished candle on exactly the sampled mark. The REST
                    # seed can lag the stream across an interval boundary.
                    step = TIMEFRAMES[timeframe]
                    end = self.latest[symbol][1]["observed_at"] // step * step
                    bars = [b for b in bars if b["time"] <= end]
                    mark = number(frame.mark)
                    if not bars or bars[-1]["time"] < end:
                        bars.append(dict(time=end, open=mark, high=mark, low=mark, close=mark, volume=0))
                    last = bars[-1]
                    bars[-1] = dict(last, close=mark, high=number(max(Decimal(last["high"]), frame.mark)),
                                    low=number(min(Decimal(last["low"]), frame.mark)))
            result["detail"] = dict(symbol=symbol, timeframe=timeframe, candles=bars[-limit:], book=book, trades=trades)
        return result
