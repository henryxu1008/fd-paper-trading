"""Source-pinned, immutable history shared by the data center and the research lab."""

import asyncio
import hashlib
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import batched

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from ..errors import APIError
from ..marketdata.provider import Bar
from .catalogue import DAY, PAIRS, TICK, TIMEFRAMES
from .data_quality import gaps
from .market import candles
from .models import CandleRecord
from .public_data import CRYPTO, REFERENCES, positive
from .sessions import has_trading_day
from .tape import TRIAL_QUOTES

EPOCH = date(1970, 1, 1)
FIELDS = ("open", "high", "low", "close", "volume")


def period(start: date, end: date, now: int) -> tuple[int, int]:
    if not (date(2000, 1, 1) <= start <= end < datetime.fromtimestamp(now, UTC).date()
            and (end - start).days < 1096):
        raise APIError("invalid_range", "Choose 1–1096 completed UTC dates since 2000")
    return (start - EPOCH).days * DAY, ((end - EPOCH).days + 1) * DAY


@dataclass(frozen=True)
class Window:
    source: str
    symbol: str
    timeframe: str
    start: int
    stop: int

    @property
    def step(self):
        return TIMEFRAMES[self.timeframe]

    @property
    def key(self):
        source = self.source
        if source == "yahoo_reference":
            source += ":" + REFERENCES[self.symbol]
        return source, self.symbol, self.timeframe

    def expected(self) -> list[int]:
        pair = PAIRS[self.symbol]
        result = []
        for ts in range(self.start, self.stop, DAY):
            if self.source == "yahoo_reference":
                if not has_trading_day(pair, EPOCH + timedelta(days=ts // DAY)):
                    continue
            elif not pair.is_open(ts):
                continue
            result.extend(range(ts, ts + DAY, self.step))
            if len(result) > 10_000:
                raise APIError("invalid_range", "Choose up to 10000 bars per symbol")
        return result


def window(tape, symbol: str, timeframe: str, start: int, stop: int) -> Window:
    if symbol not in PAIRS or timeframe not in TIMEFRAMES:
        raise APIError("invalid_range", "Unknown symbol or timeframe")
    if tape.name == "local_synthetic":
        source = tape.name
    elif symbol in CRYPTO:
        source = "binance_spot"
    elif tape.name == TRIAL_QUOTES:
        # A ticker feed cannot stand in for a pinned historical OHLCV dataset.
        raise APIError("invalid_range", "No historical archive is available for this reference feed")
    elif symbol in REFERENCES and timeframe == "1d":
        source = "yahoo_reference"
    else:
        raise APIError("invalid_range", "Reference history requires a supported daily ticker")
    return Window(source, symbol, timeframe, start, stop)


def _synthetic(symbol, timeframe, last, count):
    rows = candles(PAIRS[symbol], last + TIMEFRAMES[timeframe] - TICK, timeframe, count)
    return {row["time"]: [str(row[k]) for k in FIELDS] for row in rows}


def _checked(values) -> list[str]:
    o, h, low, c = map(positive, values[:4])
    v = Decimal(str(values[4]))
    if not low <= min(o, c) <= max(o, c) <= h or not v.is_finite() or not 0 <= v < 10**24:
        raise ValueError("Invalid candle")
    # Avoid unbounded decimal expansion on input from a remote server.
    if any(x.as_tuple().exponent < -24 for x in (o, h, low, c, v)):
        raise ValueError("Invalid precision")
    return [format(x, "f") for x in (o, h, low, c, v)]


def _references(symbol, start, stop):
    import yfinance as yf

    # Preserve the venue's session date. Do not translate it to a UTC execution time.
    frame = yf.download(REFERENCES[symbol], start=EPOCH + timedelta(days=start // DAY),
                        end=EPOCH + timedelta(days=stop // DAY), interval="1d", auto_adjust=False,
                        multi_level_index=False, threads=False, progress=False, timeout=8)
    if frame.empty:
        return {}
    if not {"Open", "High", "Low", "Close", "Volume"}.issubset(frame.columns):
        raise ValueError("Missing reference columns")
    rows = {}
    previous = start - DAY
    for row in frame.itertuples():
        if not isinstance(row.Index, datetime):
            raise ValueError("Invalid session label")
        ts = (row.Index.date() - EPOCH).days * DAY
        if not previous < ts < stop or ts < start:
            raise ValueError("Invalid or unordered reference session")
        previous = ts
        try:
            rows[ts] = _checked([row.Open, row.High, row.Low, row.Close, row.Volume])
        except (InvalidOperation, ValueError):
            continue
    return rows


def _page(w, start, stop, payload, missing):
    rows = {}
    if not isinstance(payload, list) or len(payload) > 1000:
        raise ValueError("Invalid page")
    previous = start - w.step
    for item in payload:
        if not isinstance(item, list) or len(item) < 7 or type(item[0]) is not int:
            raise ValueError("Invalid row")
        ts, ms = divmod(item[0], 1000)
        if (ms or ts % w.step or ts <= previous or ts >= stop
                or item[6] != (ts + w.step) * 1000 - 1):
            raise ValueError("Misaligned or unordered candle")
        previous = ts
        if ts in missing:
            rows[ts] = _checked(item[1:6])
    return rows


async def _binance(data, w: Window, missing: set[int]) -> dict:
    # One page at a time, with a hard bound even for a fragmented cache.
    rows = {}
    width = w.step * 1000
    for start in range(w.start, w.stop, width):
        stop = min(start + width, w.stop)
        if missing.isdisjoint(range(start, stop, w.step)):
            continue
        try:
            payload = await data.klines(w.symbol, w.timeframe, 1000, bounds=(start, stop))
            rows.update(_page(w, start, stop, payload, missing))
        except (httpx.HTTPError, InvalidOperation, ValueError, TypeError):
            break  # Keep prior pages, never a partial malformed page.
    return rows


@dataclass(frozen=True, order=True)
class Batch:
    revision: int
    recorded_at: int | None


@dataclass
class History:
    window: Window
    bars: list[Bar]
    missing: list[int]
    origins: dict[int, Batch]
    added: int

    @property
    def cached(self):
        # Another process might have supplied some of the original gaps.
        return len(self.bars) - self.added

    def export(self) -> dict:
        w = self.window
        expected = len(self.bars) + len(self.missing)
        counts = Counter(self.origins.values())
        return dict(source=w.source, symbol=w.symbol, timeframe=w.timeframe,
                    reference=REFERENCES[w.symbol] if w.source == "yahoo_reference" else None,
                    expected=expected, closed=(w.stop - w.start) // w.step - expected,
                    cached=self.cached, added=self.added, missing=self.missing, gaps=gaps(self.missing, w.step),
                    revision=max((b.revision for b in counts), default=0),
                    batches=[dict(revision=b.revision, recorded_at=b.recorded_at, count=counts[b])
                             for b in sorted(counts)],
                    fingerprint=fingerprint([self]),
                    rows=[{"time": b.ts, "revision": self.origins[b.ts].revision,
                           **{k: str(getattr(b, k)) for k in FIELDS}} for b in self.bars])


def fingerprint(histories: list[History]) -> str:
    digest = hashlib.sha256()
    for history in histories:
        w = history.window
        digest.update(f"{w.key[0]}:{w.symbol}:{w.timeframe}:{w.start}:{w.stop}\n".encode())
        for b in history.bars:
            digest.update(f"{b.ts}:{b.open}:{b.high}:{b.low}:{b.close}:{b.volume}\n".encode())
    return digest.hexdigest()


class Archive:
    def __init__(self, sessions, tape, workers):
        self.sessions, self.tape, self.workers = sessions, tape, workers
        self.locks = {}
        self.remote = asyncio.Semaphore(1)

    async def _stored(self, w):
        async with self.sessions() as session:
            c = CandleRecord
            rows = await session.execute(select(c.ts, c.ohlcv, c.revision, c.recorded_at).where(
                c.source == w.key[0], c.symbol == w.symbol, c.timeframe == w.timeframe,
                c.ts >= w.start, c.ts < w.stop,
            ))
            return {ts: (ohlcv, Batch(revision or 0, at)) for ts, ohlcv, revision, at in rows}

    async def _append(self, w, records):
        # Serialize version allocation only during the write. Other processes can
        # fetch overlapping ranges without holding a database connection or lock.
        c = CandleRecord
        async with self.sessions.begin() as session:
            await session.execute(text(
                "SELECT pg_advisory_xact_lock(hashtext('exchange_candles'), hashtext(:series))"
            ), {"series": "/".join(w.key)})
            last = await session.scalar(select(func.max(c.revision)).where(
                c.source == w.key[0], c.symbol == w.symbol, c.timeframe == w.timeframe,
            ))
            revision = (last or 0) + 1
            recorded_at = int(datetime.now(UTC).timestamp())
            added = 0
            for part in batched(records, 1000):
                stmt = insert(c).values([dict(source=w.key[0], symbol=w.symbol, timeframe=w.timeframe,
                                              ts=ts, ohlcv=values, revision=revision, recorded_at=recorded_at)
                                         for ts, values in part]).on_conflict_do_nothing()
                added += len((await session.scalars(stmt.returning(c.ts))).all())
        return added

    async def _fetch(self, w, missing, expected):
        if w.source == "local_synthetic":
            # Generate only the window spanning missing bars. The generator skips weekends.
            return await asyncio.get_running_loop().run_in_executor(
                self.workers, _synthetic, w.symbol, w.timeframe, missing[-1],
                expected.index(missing[-1]) - expected.index(missing[0]) + 1,
            )
        try:
            async with self.remote:
                if w.source == "binance_spot":
                    return await _binance(self.tape.data, w, set(missing))
                return await asyncio.to_thread(_references, w.symbol, missing[0], missing[-1] + DAY)
        except (httpx.HTTPError, InvalidOperation, ValueError, TypeError, OSError, AttributeError):
            # Keep available cached results visible. A partial series cannot be backtested.
            return {}

    async def load(self, symbol, timeframe, start, stop, *, cached_only=False) -> History:
        w = window(self.tape, symbol, timeframe, start, stop)
        expected = await asyncio.to_thread(w.expected)
        if not expected:
            return History(w, [], [], {}, 0)
        added = 0
        if cached_only:
            # Read one committed snapshot without queuing behind an in-flight download.
            data = await self._stored(w)
        else:
            data, added = await self._fill(w, expected)
        return History(w, [Bar(ts, *map(Decimal, data[ts][0])) for ts in expected if ts in data],
                       [ts for ts in expected if ts not in data],
                       {ts: data[ts][1] for ts in expected if ts in data}, added)

    async def _fill(self, w, expected):
        # Keys are bounded by the instrument and interval catalogues, never by dates or users.
        async with self.locks.setdefault(w.key, asyncio.Lock()):
            data = await self._stored(w)
            needed = [ts for ts in expected if ts not in data]
            if not needed:
                return data, 0
            fresh = await self._fetch(w, needed, expected)
            records = [(ts, fresh[ts]) for ts in needed if ts in fresh]
            if not records:
                return data, 0
            added = await self._append(w, records)
            # Use canonical values and acquisition evidence even if another writer won.
            return await self._stored(w), added
