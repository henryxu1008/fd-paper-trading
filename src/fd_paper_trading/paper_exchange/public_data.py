"""Market data only. No authentication, private endpoints or order transport."""

import asyncio
import json
import logging
import math
import time
from collections import defaultdict, deque
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import httpx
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
    prices = [number(positive(x).normalize()) for x in (o, h, l, c)]
    volume = float(volume)
    if not math.isfinite(volume) or volume < 0:
        raise ValueError("Invalid volume")
    return dict(time=int(ts), open=prices[0], high=prices[1], low=prices[2], close=prices[3], volume=volume)


def _reference_data() -> dict:
    import yfinance as yf

    frame = yf.download(list(REFERENCES.values()), interval="1m", period="5d", threads=3,
                        progress=False, auto_adjust=False, timeout=8, ignore_tz=False)
    if frame.empty:
        return {}
    frame.index = frame.index.tz_convert("UTC")
    result = {}
    for symbol, ticker in REFERENCES.items():
        try:
            rows = frame.xs(ticker, axis=1, level=1).dropna(subset=["Open", "High", "Low", "Close"])
            if rows.empty:
                continue
            recent = rows[rows.index >= rows.index[-1] - timedelta(hours=24)]
            pair = PAIRS[symbol]
            rows = rows.round(pair.precision)
            price = positive(rows.Close.iloc[-1]).quantize(pair.price_step)
            if price <= pair.price(pair.spread_ticks + 11 * max(1, pair.spread_ticks // 2)):
                continue
            ts = int(rows.index[-1].timestamp())
            # No exchange book for a minute bar. Label this simulated liquidity explicitly.
            summary = {
                "source": "yahoo_reference", "reference": ticker, "observed_at": ts,
                "price": number(price), "open_price": str(positive(recent.Open.iloc[0])),
                "high": str(positive(recent.High.max())), "low": str(positive(recent.Low.min())),
                "volume": float(recent.Volume.sum()), "book": _book(pair, ts, price),
            }
            result[symbol] = summary, rows
        except (KeyError, ValueError, InvalidOperation):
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

    def __init__(self):
        self.tickers = {}
        self.books = {}
        self.trades = defaultdict(lambda: deque(maxlen=30))
        self.references = {}
        self.bars = {}
        self.live_bars = {}
        self.closed = {}
        self.loading = {}
        self._requests = asyncio.Semaphore(3)
        self.offset = 0.0
        self.client = None
        self.backup = False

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

    def accept(self, message: dict, now: float) -> None:
        stream, data = message["stream"], message["data"]
        symbol, channel = stream.split("@")
        symbol = symbol.upper()
        if symbol not in CRYPTO or data.get("s", symbol) != symbol:
            raise ValueError("Unexpected symbol")
        if channel == "depth20":
            serial = int(data["lastUpdateId"])
            last = self.books.get(symbol)
            if last and serial <= last[0]:
                return
            self.books[symbol] = serial, now, parse_book(data)
            return
        at = int(data["E"]) / 1000
        if not -2 <= now - self.offset - at <= 10:
            return
        if channel == "ticker":
            if symbol in self.tickers and at <= self.tickers[symbol][0]:
                return
            px, op, high, low = [number(positive(data[k]).normalize()) for k in ("c", "o", "h", "l")]
            self.tickers[symbol] = at, now, {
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
            trades.appendleft({"serial": int(data["a"]), "price": number(positive(data["p"]).normalize()),
                               "quantity": float(positive(data["q"])), "time": int(data["T"]) // 1000,
                               "side": "SELL" if data["m"] else "BUY"})

    def observations(self, now: int):
        for symbol, (serial, received, book) in list(self.books.items()):
            ticker = self.tickers.get(symbol)
            if not ticker or now - received > 4 or now - ticker[1] > 5:
                continue
            yield symbol, {**ticker[2], "book": book, "source": "binance_spot",
                           "transport": "secondary" if self.backup else "primary",
                           "observed_at": int(received - self.offset), "serial": serial,
                           "received_at": int(min(received, ticker[1]))}
        for symbol, (summary, _) in list(self.references.items()):
            yield symbol, {**summary, "serial": summary["observed_at"]}

    async def stream(self):
        channels = ["ticker", "depth20", "aggTrade", *("kline_" + tf for tf in TIMEFRAMES)]
        streams = "/".join(f"{s.lower()}@{ch}" for s in CRYPTO for ch in channels)
        delay = 1
        while True:
            try:
                started = time.time()
                r = await self._get("/time")
                self.offset = (time.time() + started) / 2 - int(r.json()["serverTime"]) / 1000
                if abs(self.offset) > 90:
                    raise ValueError("Local clock outside tolerance")
                endpoint = BACKUP_WSS if self.backup else WSS
                async with connect(endpoint + streams, open_timeout=10, close_timeout=2, max_queue=64) as socket:
                    while True:
                        message = await asyncio.wait_for(socket.recv(), timeout=8)
                        self.accept(json.loads(message), time.time())
                        delay = 1
            except (httpx.HTTPError, OSError, TimeoutError, WebSocketException, KeyError, TypeError,
                    ValueError, InvalidOperation) as error:
                self.tickers.clear()
                self.books.clear()
                if transport_failure(error):
                    self.backup = not self.backup
                log.warning("Public feed interrupted (%s), retry in %ds", type(error).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)

    async def references_loop(self):
        while True:
            try:
                self.references.update(await asyncio.to_thread(_reference_data))
            except Exception:
                log.exception("Could not refresh delayed references")
            await asyncio.sleep(60 if time.gmtime().tm_wday < 5 else 900)

    def candles(self, pair: Pair, timeframe: str, limit: int) -> list:
        """Keep REST seeds off the quote path. Newer streaming bars win over older seeds."""
        key = pair.symbol, timeframe
        cached, bars = self.bars.get(key, (0, []))
        if (key not in self.loading and self.client and (not cached or time.monotonic() - cached > 30)
                and (pair.symbol in CRYPTO or pair.symbol in self.references)):
            self.loading[key] = asyncio.create_task(self._seed(pair.symbol, timeframe, bars))
        combined = {bar["time"]: bar for bar in bars}
        for ts, (_, bar) in self.live_bars.get(key, {}).items():
            if ts not in combined or bar["volume"] >= combined[ts]["volume"]:
                combined[ts] = bar
        return [combined[ts] for ts in sorted(combined)[-limit:]]

    async def _seed(self, symbol: str, timeframe: str, bars: list):
        try:
            async with self._requests:
                if symbol in CRYPTO:
                    response = await self._get("/klines", params={
                        "symbol": symbol, "interval": timeframe, "limit": 300,
                    })
                    bars = [candle(r[0] // 1000, *r[1:6]) for r in response.json()]
                    if len(bars) >= 2:
                        key = symbol, timeframe
                        self.closed[key] = max(bars[-2]["time"], self.closed.get(key, 0))
                else:
                    bars = await asyncio.to_thread(_reference_candles, self.references[symbol][1], timeframe)
        except (httpx.HTTPError, TypeError, InvalidOperation, ValueError, KeyError, IndexError):
            log.warning("Public bars unavailable for %s", symbol)
        finally:
            self.loading.pop((symbol, timeframe), None)
            self.bars[symbol, timeframe] = time.monotonic(), bars
