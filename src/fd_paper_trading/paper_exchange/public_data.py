"""Market data only. No authentication, private endpoints or order transport."""

import asyncio
import json
import logging
import math
import time
from collections import defaultdict, deque
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

import httpx
import pandas as pd
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from .catalogue import PAIRS, QUANTITY_STEP, TIMEFRAMES, Pair
from .market import _book
from .rules import number

log = logging.getLogger(__name__)
REST = "https://data-api.binance.vision/api/v3"
WSS = "wss://data-stream.binance.vision/stream?streams="
BACKUP_REST = "https://api.binance.com/api/v3"
BACKUP_WSS = "wss://stream.binance.com:443/stream?streams="
CRYPTO = tuple(p.symbol for p in PAIRS.values() if p.category == "crypto")
SPOT_CHANNELS = ("ticker", "depth20", "depth", "aggTrade", *("kline_" + tf for tf in TIMEFRAMES))
SPOT_STREAMS = "/".join(f"{s.lower()}@{ch}" for s in CRYPTO for ch in SPOT_CHANNELS)
OKX_TICKERS = "https://www.okx.com/api/v5/market/tickers"
OKX_SYMBOLS = {f"{PAIRS[s].base}-{PAIRS[s].quote}": s for s in CRYPTO}
MAX_DEVIATION = Decimal("0.03")
# Yahoo futures are reference instruments, not spot metals or deliverable contracts.
REFERENCES = {
    "XAUUSD": "GC=F", "XAGUSD": "SI=F", "WTIUSD": "CL=F", "XPTUSD": "PL=F",
    "BCOUSD": "BZ=F", "HGUSD": "HG=F", "NGUSD": "NG=F",
    "EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "JPY=X", "AUDUSD": "AUDUSD=X",
    **{p.symbol: p.base for p in PAIRS.values() if p.category == "stock"},
}


def positive(value) -> Decimal:
    d = Decimal(str(value))
    if not d.is_finite() or not Decimal("0.000000000001") <= d < 10**12:
        raise ValueError("Out-of-range market value")
    return d


def levels(items: list, asks: bool) -> list[dict]:
    result = []
    total = Decimal(0)
    previous = None
    for price, size in items[:20]:
        px = positive(price)
        if previous is not None and (px <= previous if asks else px >= previous):
            raise ValueError("Unsorted depth")
        previous = px
        qty = positive(size).quantize(QUANTITY_STEP, rounding="ROUND_DOWN")
        if not qty:
            continue
        total += qty
        result.append({"price": number(px.normalize()), "quantity": float(qty), "total": float(total)})
        if len(result) == 12:
            break
    if not result:
        raise ValueError("Empty depth")
    return result


def parse_book(data: dict) -> dict:
    asks, bids = levels(data["asks"], True), levels(data["bids"], False)
    if Decimal(bids[0]["price"]) >= Decimal(asks[0]["price"]):
        raise ValueError("Crossed depth")
    return {"asks": asks, "bids": bids}


def candle(ts, o, h, l, c, volume):
    prices = [positive(x).normalize() for x in (o, h, l, c)]
    if prices[1] != max(prices) or prices[2] != min(prices):
        raise ValueError("Inconsistent candle")
    prices = [number(x) for x in prices]
    volume = float(volume)
    if not math.isfinite(volume) or volume < 0:
        raise ValueError("Invalid volume")
    return dict(time=int(ts), open=prices[0], high=prices[1], low=prices[2], close=prices[3], volume=volume)


class ReferenceProvider(Protocol):
    """Return one-minute OHLCV bars with timezone-aware indices, keyed by instrument."""

    source: str
    tickers: Mapping[str, str]

    def fetch(self) -> dict[str, pd.DataFrame]: ...


class YahooReferences:
    source = "yahoo_reference"
    tickers = REFERENCES

    def fetch(self) -> dict[str, pd.DataFrame]:
        import yfinance as yf

        frame = yf.download(list(self.tickers.values()), interval="1m", period="5d", threads=3,
                            progress=False, auto_adjust=False, timeout=8, ignore_tz=False)
        if frame.empty:
            return {}
        return {symbol: frame.xs(ticker, axis=1, level=1) for symbol, ticker in self.tickers.items()
                if ticker in frame.columns.get_level_values(1)}


def _reference_data(provider: ReferenceProvider, now: int) -> dict:
    result = {}
    for symbol, frame in provider.fetch().items():
        if symbol not in REFERENCES or symbol not in provider.tickers:
            continue
        try:
            rows = frame.dropna(subset=["Open", "High", "Low", "Close"]).tz_convert("UTC")
            if rows.empty:
                continue
            ts = int(rows.index[-1].timestamp())
            if ts > now or not rows.index.is_monotonic_increasing or not rows.index.is_unique:
                raise ValueError("Invalid reference timestamps")
            pair = PAIRS[symbol]
            rows = rows.round(pair.precision)
            recent = rows[rows.index >= rows.index[-1] - timedelta(hours=24)]
            last = rows.iloc[-1]
            candle(ts, last.Open, last.High, last.Low, last.Close, last.Volume)
            price = positive(rows.Close.iloc[-1]).quantize(pair.price_step)
            if price <= pair.price(pair.spread_ticks + 11 * max(1, pair.spread_ticks // 2)):
                continue
            # No exchange book for a minute bar. Label this simulated liquidity explicitly.
            summary = {
                "source": provider.source, "reference": provider.tickers[symbol], "observed_at": ts,
                "price": number(price), "open_price": str(positive(recent.Open.iloc[0])),
                "high": str(positive(recent.High.max())), "low": str(positive(recent.Low.min())),
                "volume": float(recent.Volume.sum()), "book": _book(pair, ts, price),
            }
            result[symbol] = summary, rows
        except (KeyError, ValueError, TypeError, InvalidOperation):
            log.warning("Reference unavailable for %s", symbol)
    return result


def _reference_candles(rows, timeframe):
    # Only complete data supplied by the provider. No fabricated overnight bars.
    resampled = rows.resample(f"{TIMEFRAMES[timeframe]}s").agg({
        "Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum",
    }).dropna()
    return [candle(t.timestamp(), r.Open, r.High, r.Low, r.Close, r.Volume)
            for t, r in resampled.tail(300).iterrows()]


def transport_failure(error: Exception) -> bool:
    """Switch only for unavailability, never for throttling, policy or invalid data."""
    if isinstance(error, (httpx.HTTPStatusError, InvalidStatus)):
        return 500 <= error.response.status_code < 600
    if isinstance(error, ConnectionClosed):
        return error.rcvd is None or error.rcvd.code in (1000, 1001, 1011, 1012)
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError, TimeoutError, OSError))


class PublicData:
    """One combined connection across all users, never a connection per browser."""

    def __init__(self, reference_provider: ReferenceProvider | None = None):
        self.tickers = {}
        self.books = {}
        self.depth_events = defaultdict(lambda: deque(maxlen=8))
        self.trades = defaultdict(lambda: deque(maxlen=30))
        self.last_trade_at = {}
        self.references = {}
        self.reference_provider = reference_provider or YahooReferences()
        self.comparisons: dict[str, tuple[int, Decimal]] = {}
        self.anomalies: set[str] = set()
        self.bars = {}
        self.live_bars = {}
        self.closed = {}
        self.loading = {}
        self._requests = asyncio.Semaphore(3)
        self.offset = 0.0
        self.client = None
        self.backup = False
        self.connection = 0

    async def _get(self, path: str, **kwargs):
        # Only public clock and kline requests may use the secondary host.
        if path not in ("/time", "/klines"):
            raise ValueError("Unsupported market data request")
        try:
            response = await self.client.get(REST + path, **kwargs)
            response.raise_for_status()
        except httpx.HTTPError as error:
            if not transport_failure(error):
                raise
            response = await self.client.get(BACKUP_REST + path, **kwargs)
            response.raise_for_status()
        return response

    def disconnect(self):
        self.connection += 1
        self.tickers.clear()
        self.books.clear()
        self.depth_events.clear()

    def accept(self, message: dict, now: float) -> None:
        stream, data = message["stream"], message["data"]
        symbol, channel = stream.split("@")
        symbol = symbol.upper()
        if symbol not in CRYPTO or data.get("s", symbol) != symbol:
            raise ValueError("Unexpected symbol")
        if channel == "depth":
            # Use diff messages only as time evidence, never as price levels.
            # A ticker or an adjacent update ID cannot date a partial book.
            event, first, final = data.get("E"), data.get("U"), data.get("u")
            if (data.get("e") == "depthUpdate" and data.get("s") == symbol
                    and all(type(n) is int and n > 0 for n in (event, first, final))
                    and first <= final and 0 <= now - self.offset - event / 1000 <= 4):
                events = self.depth_events[symbol]
                if not events or final > events[-1][0]:
                    events.append((final, event))
            return
        if channel == "depth20":
            try:
                # Never coerce a fractional ID to the integer of a different book.
                serial = data.get("lastUpdateId")
                if type(serial) is not int or serial <= 0:
                    raise ValueError("Invalid depth update ID")
                last = self.books.get(symbol)
                if last and serial <= last[0]:
                    return
                event = data.get("E")
                if event is not None and (type(event) is not int or event <= 0
                                          or not 0 <= now - self.offset - event / 1000 <= 4):
                    raise ValueError("Invalid depth event time")
                self.books[symbol] = serial, now, parse_book(data), event
            except (ValueError, InvalidOperation, TypeError, KeyError):
                self.books.pop(symbol, None)
                self.anomalies.add(symbol)
                raise
            return
        at = int(data["E"]) / 1000
        if not -2 <= now - self.offset - at <= 10:
            return
        if channel == "ticker":
            if symbol in self.tickers and at <= self.tickers[symbol][0]:
                return
            px, op, high, low = [number(positive(data[k]).normalize()) for k in ("c", "o", "h", "l")]
            self.tickers[symbol] = at, min(now, at + self.offset), {
                "price": px, "open_price": op, "high": high, "low": low, "volume": float(positive(data["v"])),
            }
        elif channel.startswith("kline_"):
            k = data["k"]
            interval = k["i"]
            if interval not in TIMEFRAMES or channel != "kline_" + interval:
                raise ValueError("Unexpected candle interval")
            key = symbol, interval
            recent = self.live_bars.setdefault(key, {})
            ts = int(k["t"]) // 1000
            if ts not in recent or at > recent[ts][0]:
                recent[ts] = at, candle(ts, k["o"], k["h"], k["l"], k["c"], k["v"])
            if k.get("x"):
                self.closed[key] = max(ts, self.closed.get(key, 0))
            if len(recent) > 3:
                del recent[min(recent)]
        elif channel == "aggTrade":
            trades = self.trades[symbol]
            if trades and int(data["a"]) <= trades[0]["serial"]:
                return
            trade_at = int(data["T"]) / 1000
            if trade_at > at or trade_at < self.last_trade_at.get(symbol, 0):
                return
            trades.appendleft({"serial": int(data["a"]), "price": number(positive(data["p"]).normalize()),
                               "quantity": float(positive(data["q"])), "time": int(data["T"]) // 1000,
                               "side": "SELL" if data["m"] else "BUY"})
            self.last_trade_at[symbol] = trade_at

    def observations(self, now: int):
        for symbol, (serial, received, book, event) in list(self.books.items()):
            ticker = self.tickers.get(symbol)
            if not ticker or now - received > 4 or now - ticker[1] > 5:
                continue
            px = Decimal(ticker[2]["price"])
            bid = Decimal(book["bids"][0]["price"])
            ask = Decimal(book["asks"][0]["price"])
            if (not Decimal(ticker[2]["low"]) <= px <= Decimal(ticker[2]["high"])
                    or max(abs(ask - px), abs(bid - px)) > MAX_DEVIATION * px
                    or self.divergent(symbol, px, now)):
                self.anomalies.add(symbol)
                continue
            # Keep ms precision for ordering rapid trades even though the display uses seconds.
            trade_at = self.last_trade_at.get(symbol)
            newer = trade_at is not None and ticker[0] <= trade_at < now + 1 - self.offset
            last_price = self.trades[symbol][0]["price"] if newer else ticker[2]["price"]
            clock = "depth20" if event is not None else None
            if event is None:
                event = next((ms for update, ms in self.depth_events[symbol] if update == serial
                              and 0 <= received - self.offset - ms / 1000 <= 4), None)
                if event is not None:
                    clock = "depth"
            yield symbol, {**ticker[2], "last_price": last_price,
                           "book": book, "source": "binance_spot", "connection": self.connection,
                           "transport": "secondary" if self.backup else "primary",
                           "observed_at": int(ticker[0]), "serial": serial,
                           "depth_event_ms": event, "depth_clock": clock, "depth_received_ms": int(received * 1000),
                           "received_at": int(min(received, ticker[1]))}
        for symbol, (summary, _) in list(self.references.items()):
            yield symbol, {**summary, "serial": summary["observed_at"]}

    def comparison(self, symbol: str, now: int) -> tuple[int | None, Decimal | None]:
        row = self.comparisons.get(symbol)
        return row if row and 0 <= now - row[0] <= 30 else (None, None)

    def divergent(self, symbol: str, price: Decimal, now: int) -> bool:
        _, other = self.comparison(symbol, now)
        return other is not None and abs(other - price) > MAX_DEVIATION * price

    async def refresh_comparisons(self) -> None:
        response = await self.client.get(OKX_TICKERS, params={"instType": "SPOT"})
        response.raise_for_status()
        page = response.json()
        if page["code"] != "0" or not isinstance(page["data"], list):
            raise ValueError("Unexpected comparison response")
        now = int(time.time())
        for row in page["data"]:
            try:
                symbol = OKX_SYMBOLS.get(row["instId"])
                if not symbol or row["instType"] != "SPOT":
                    continue
                at = int(row["ts"]) // 1000
                if 0 <= now - at <= 30 and at > self.comparisons.get(symbol, (0,))[0]:
                    self.comparisons[symbol] = at, positive(row["last"])
            except (TypeError, KeyError, ValueError, InvalidOperation, OverflowError):
                continue

    async def stream(self):
        delay = 1
        while True:
            try:
                started = time.time()
                r = await self._get("/time")
                self.offset = (time.time() + started) / 2 - int(r.json()["serverTime"]) / 1000
                if abs(self.offset) > 90:
                    raise ValueError("Local clock outside tolerance")
                endpoint = BACKUP_WSS if self.backup else WSS
                async with connect(endpoint + SPOT_STREAMS, open_timeout=10, close_timeout=2, max_queue=64) as socket:
                    while True:
                        message = await asyncio.wait_for(socket.recv(), timeout=8)
                        self.accept(json.loads(message), time.time())
                        delay = 1
            except (httpx.HTTPError, OSError, TimeoutError, WebSocketException, KeyError, TypeError,
                    ValueError, InvalidOperation, OverflowError) as error:
                self.disconnect()
                if transport_failure(error):
                    self.backup = not self.backup
                log.warning("Public feed interrupted (%s), retry in %ds", type(error).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)

    async def refresh_references(self, now: int):
        from .sessions import public_session, warm_sessions

        await asyncio.to_thread(warm_sessions, now)
        updates = await asyncio.to_thread(_reference_data, self.reference_provider, now)
        for symbol, row in updates.items():
            current = self.references.get(symbol)
            if not current or row[0]["observed_at"] > current[0]["observed_at"]:
                self.references[symbol] = row
        active = {symbol for symbol in REFERENCES if public_session(symbol, now)["open"]}
        if active and not any(s in updates and now - updates[s][0]["observed_at"] <= 180 for s in active):
            raise RuntimeError("No recent reference data during an open session")
        return bool(active)

    def _seed_due(self, symbol, cached, bars):
        return (not cached or time.monotonic() - cached > 30) and (symbol in CRYPTO or symbol in self.references)

    def candles(self, pair: Pair, timeframe: str, limit: int) -> list:
        """Keep REST seeds off the quote path. Newer streaming bars win over older seeds."""
        key = pair.symbol, timeframe
        cached, bars = self.bars.get(key, (0, []))
        if key not in self.loading and self.client and self._seed_due(pair.symbol, cached, bars):
            self.loading[key] = asyncio.create_task(self._seed(pair.symbol, timeframe, bars))
        combined = {bar["time"]: bar for bar in bars}
        for ts, (_, bar) in self.live_bars.get(key, {}).items():
            if ts not in combined or bar["volume"] >= combined[ts]["volume"]:
                combined[ts] = bar
        return [combined[ts] for ts in sorted(combined)[-limit:]]

    async def klines(self, symbol: str, timeframe: str, limit: int, *, bounds=None):
        """Common host policy and request budget for display and historical bars."""
        params = {"symbol": symbol, "interval": timeframe, "limit": limit}
        if bounds is not None:
            start, stop = bounds
            params.update(startTime=start * 1000, endTime=stop * 1000 - 1)
        async with self._requests:
            return (await self._get("/klines", params=params)).json()

    async def _seed(self, symbol: str, timeframe: str, bars: list):
        try:
            if symbol in CRYPTO:
                page = await self.klines(symbol, timeframe, 300)
                bars = [candle(r[0] // 1000, *r[1:6]) for r in page]
                if len(bars) >= 2:
                    key = symbol, timeframe
                    self.closed[key] = max(bars[-2]["time"], self.closed.get(key, 0))
            else:
                async with self._requests:
                    bars = await asyncio.to_thread(_reference_candles, self.references[symbol][1], timeframe)
        except (httpx.HTTPError, TypeError, InvalidOperation, ValueError, KeyError, IndexError):
            log.warning("Public bars unavailable for %s", symbol)
        finally:
            self.loading.pop((symbol, timeframe), None)
            self.bars[symbol, timeframe] = time.monotonic(), bars
