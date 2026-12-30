"""Independent, read-only public feeds for the isolated practice trial."""

import asyncio
import json
import logging
import time
from decimal import Decimal, InvalidOperation
from types import MappingProxyType

import httpx

from .catalogue import PAIRS, TIMEFRAMES
from .day_window import INTERVAL, STEP, DayWindow
from .public_data import CRYPTO, MAX_DEVIATION, PublicData, candle, parse_book, positive
from .rules import number

log = logging.getLogger(__name__)
READER = "http://quote-feed:8080"
XYZ_INTERVAL = 3
FX = {"EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY", "AUDUSD": "AUD/USD"}
XYZ = {
    "XAUUSD": "xyz:GOLD", "XAGUSD": "xyz:SILVER", "XPTUSD": "xyz:PLATINUM",
    "WTIUSD": "xyz:CL", "BCOUSD": "xyz:BRENTOIL", "HGUSD": "xyz:COPPER", "NGUSD": "xyz:NATGAS",
    **{stock + "USD": "xyz:" + stock for stock in ("AAPL", "AMZN", "TSLA", "NVDA", "MSFT")},
}
_FEEDS = {"spot": CRYPTO, "fx": FX, "xyz": XYZ}
_SYMBOLS = {v: k for k, v in (FX | XYZ).items()}


class TrialReferences:
    tickers = MappingProxyType(FX | XYZ)
    source = "trial_references"

    def fetch(self):
        raise RuntimeError("Trial references arrive only from the isolated reader")


def _book(row):
    bids, asks = row["levels"]
    book = parse_book({side: [(r["px"], r["sz"]) for r in levels]
                       for side, levels in (("bids", bids), ("asks", asks))})
    bid, ask = (Decimal(book[side][0]["price"]) for side in ("bids", "asks"))
    if ask - bid > MAX_DEVIATION * bid:
        raise ValueError("Excessive reference spread")
    return book, (bid + ask) / 2


def _bars(symbol, interval, page, now):
    result = []
    step = TIMEFRAMES[interval]
    for item in page["data"] if symbol in FX else page:
        if symbol in FX:
            # gTrade timestamps the first observation within the UTC bucket.
            ts = item["time"] // 1000
            ts -= ts % step
            bar = candle(ts, *(item[k] for k in ("open", "high", "low", "close")), 0)
            bar["volume"] = None
        elif symbol in XYZ:
            if item["s"] != XYZ[symbol] or item["i"] != interval:
                raise ValueError("Mismatched reference bar")
            bar = candle(item["t"] // 1000, *(item[k] for k in ("o", "h", "l", "c", "v")))
        else:
            bar = candle(item[0] // 1000, *item[1:6])
        ts = bar["time"]
        if not 0 < ts <= now or ts % step or (result and ts <= result[-1]["time"]):
            raise ValueError("Unordered or invalid candle")
        result.append(bar)
    return result[-300:]


class TrialPublicData(PublicData):
    """All sockets terminate at the private reader. No account or fallback endpoints."""

    def __init__(self):
        super().__init__(TrialReferences())
        self.epochs = {"fx": 0, "xyz": 0}
        self.marks = {}
        self._history = asyncio.Lock()
        self.windows: dict[str, DayWindow] = {}
        self._gap_retry: dict[str, int] = {}

    @staticmethod
    def source_for(symbol):
        if symbol in CRYPTO:
            return "binance_spot"
        if symbol in XYZ:
            return "hyperliquid_xyz"
        return "gtrade_fx" if symbol in FX else "unavailable"

    def connection_for(self, symbol):
        if symbol in CRYPTO:
            return self.connection
        return self.epochs["fx" if symbol in FX else "xyz"]

    def _receive(self, source, message, now):
        if source == "spot":
            self.accept(message, now)
            return
        fx = source == "fx"
        for row in message:
            symbol = _SYMBOLS.get(row.get("market" if fx else "coin"))
            if symbol not in _FEEDS[source]:
                continue
            try:
                serial = row["updatedAt" if fx else "time"]
                if type(serial) is not int or serial <= 0 or serial > (now + 1) * 1000:
                    raise ValueError("Invalid event clock")
                if serial <= self.marks.get(symbol, {}).get("serial", 0):
                    continue
                if fx:
                    book, price = None, positive(row["mark"])
                    if abs(positive(row["index"]) - price) > MAX_DEVIATION * price:
                        raise ValueError("Divergent mark")
                else:
                    book, price = _book(row)
                self.marks[symbol] = dict(
                    price=number(price.normalize()), observed_at=serial // 1000, received_at=int(now),
                    source=self.source_for(symbol), reference=self.reference_provider.tickers[symbol],
                    simulated_depth=fx, book=book, serial=serial, connection=self.epochs[source],
                )
            except (ValueError, TypeError, InvalidOperation, KeyError, IndexError):
                self.anomalies.add(symbol)
                self.marks.pop(symbol, None)

    def observations(self, now):
        yield from super().observations(now)
        for symbol, row in self.marks.items():
            # Never move a timestamp forward to fill a quiet or disconnected market.
            if row["observed_at"] <= now and row["received_at"] <= now:
                yield symbol, row.copy()

    def _lost(self, source):
        if source == "spot":
            self.disconnect()
        else:
            self.epochs[source] += 1
            for symbol in _FEEDS[source]:
                self.marks.pop(symbol, None)

    async def _listen(self, source):
        delay = 1
        while True:
            try:
                if source == "spot":
                    start = time.time()
                    result = await self.client.get(READER + "/time")
                    exchange_time = int(result.raise_for_status().json()["serverTime"]) / 1000
                    self.offset = (time.time() + start) / 2 - exchange_time
                    if abs(self.offset) > 3:
                        raise ValueError("Exchange clock skew")
                    # The reader is accepting requests. Warm shared charts once,
                    # outside the socket path, including after an initial outage.
                    for symbol in CRYPTO:
                        self.candles(PAIRS[symbol], "1m", 300)
                async with self.client.stream("GET", READER + "/live/" + source, timeout=12) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        self._receive(source, json.loads(line), time.time())
                        delay = 1
            except (httpx.HTTPError, ValueError, TypeError, InvalidOperation, KeyError, AttributeError,
                    IndexError, OverflowError) as error:
                log.warning("Trial %s stream interrupted (%s)", source, type(error).__name__)
            finally:
                self._lost(source)
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)

    async def stream(self):
        async with asyncio.TaskGroup() as group:
            for source in _FEEDS:
                group.create_task(self._listen(source))
            group.create_task(self._warm_windows())

    async def _warm_windows(self):
        # Share the chart cache, single-flight tasks and upstream rate limit.
        # Spread background requests so an interactive chart can interleave.
        # A provider may publish the final closed candle after the boundary.
        # Retry a partial window once, without polling a weekend-long gap.
        while True:
            for symbol in self.reference_provider.tickers:
                now = int(time.time())
                window = self.windows.get(symbol)
                end = now - now % STEP
                partial = (window and window.end == end and window.values is None
                           and self._gap_retry.get(symbol) != end and now - end >= 120)
                if not window or window.end != end or partial:
                    self.candles(PAIRS[symbol], INTERVAL, 300)
                    if partial and (symbol, INTERVAL) in self.loading:
                        self._gap_retry[symbol] = end
                    if symbol in XYZ:
                        await asyncio.sleep(XYZ_INTERVAL + 0.1)
            await asyncio.sleep(min(30, STEP - time.time() % STEP + 1))

    async def _get(self, path, **kwargs):
        # The inherited arbitrary-range archive and secondary hosts are disabled.
        raise ValueError("Trial supports only the bounded chart window")

    async def refresh_comparisons(self):
        raise ValueError("No cross-venue comparison in trials")

    def _seed_due(self, symbol, cached, bars):
        # Empty results during startup must not hide the first chart for 30s.
        return (self.source_for(symbol) != "unavailable" and
                (not cached or time.monotonic() - cached >= (30 if bars else 2)))

    async def _seed(self, symbol, timeframe, bars):
        key = symbol, timeframe
        try:
            if timeframe not in TIMEFRAMES or self.source_for(symbol) == "unavailable":
                raise ValueError("Unsupported chart")
            path = f"{READER}/bars/{symbol}/{timeframe}"
            if symbol in XYZ:
                async with self._history:
                    requested = int(time.time())
                    response = await self.client.get(path)
                    if response.status_code == 429:
                        await asyncio.sleep(3)
                        requested = int(time.time())
                        response = await self.client.get(path)
            else:
                async with self._requests:
                    requested = int(time.time())
                    response = await self.client.get(path)
            now = int(time.time())
            updated = _bars(symbol, timeframe, response.raise_for_status().json(), now)
            if timeframe == INTERVAL and symbol in self.reference_provider.tickers:
                window = DayWindow.from_bars(updated, requested)
                previous = self.windows.get(symbol)
                # A shorter chart retry cannot invalidate an already complete
                # window for the very same close or promote a cached open bar.
                if not previous or previous.end != window.end or window.values or not previous.values:
                    self.windows[symbol] = window
            if updated and (not bars or updated[-1]["time"] >= bars[-1]["time"]):
                bars = updated
                closed = [b["time"] for b in bars if b["time"] + TIMEFRAMES[timeframe] <= now]
                if closed:
                    self.closed[key] = max(closed[-1], self.closed.get(key, 0))
        except (httpx.HTTPError, TypeError, InvalidOperation, ValueError, KeyError, IndexError, OverflowError):
            log.warning("Trial bars unavailable for %s", symbol)
        finally:
            self.loading.pop(key, None)
            self.bars[key] = time.monotonic(), bars
