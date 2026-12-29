"""Coalesced public snapshots and private valuations, scoped to a single venue."""

import asyncio
import base64
import gzip
from contextvars import Context
from dataclasses import dataclass, field
from functools import cached_property, lru_cache

import orjson
from async_batcher import AsyncBatcher
from async_lru import alru_cache

from ..errors import APIError
from . import access, risk, stream_views
from .assets import RATES
from .catalogue import FUTURES_FEE, GRANT, LEVERAGES, QUANTITY_STEP, SPOT_FEE, TICKERS, TIMEFRAMES
from .portfolio import observed_portfolio
from .rules import FUNDING_INTERVAL, PREMIUM_RATES, liquidation_preview, number
from .service import Exchange, resolve_pair


@dataclass(frozen=True)
class MarketSnapshot:
    """Share encoded public data for exactly the lifetime of its market snapshot."""

    data: dict

    @cached_property
    def _fragment(self):
        # Fragment accepts raw JSON, so only ever wrap our own encoder's output.
        return orjson.Fragment(orjson.dumps(self.data))

    @cached_property
    def public_text(self) -> str:
        return orjson.dumps({"market": self._fragment}).decode()

    @cached_property
    def public_gzip(self) -> bytes:
        # Only public snapshots are eligible. One complete, independently
        # decodable message per tick and revision, shared across subscribers.
        return gzip.compress(self.public_text.encode(), compresslevel=1, mtime=0)

    @cached_property
    def _encoded_market(self):
        # Only the public gzip member goes through this cache. A text
        # envelope carries the owner's state outside the compressor.
        return base64.b64encode(self.public_gzip).decode("ascii")

    def private_text(self, account: dict, *, delta: bool, packed_market: bool = False) -> str:
        # Private fields are assembled per socket and never stored on this object.
        if delta:
            message = {"account_delta": {k: v for k, v in account.items() if k != "history"}}
        else:
            message = {"account": account}
        if packed_market:
            return orjson.dumps({"market_gzip": self._encoded_market, **message}).decode()
        return orjson.dumps({"market": self._fragment, **message}).decode()


@dataclass
class _Revision:
    stamp: object = field(default_factory=object)


class ExchangeFeed:
    """One in-flight market read per subscription and one valuation per owner per second."""

    def __init__(self, state):
        self.state = state
        # Each venue owns both caches. Only immutable response data is shared.
        self._snapshots = alru_cache(maxsize=128, ttl=state.exchange_tape.tick)(self._market)
        self._accounts = alru_cache(maxsize=2048, ttl=1)(self._account)
        self._owners = lru_cache(maxsize=2048)(lambda owner: _Revision())
        # Bound dispatcher concurrency separately from the order connection
        # pool. No batch may inherit one subscriber's tracing context.
        options = dict(max_queue_time=0.004, max_batch_size=64, max_queue_size=2048,
                       concurrency=3, log_exceptions=False, discard_cancelled=True, processor_context=Context())
        self._frames = AsyncBatcher.from_callable(self._read_batch, **options)
        self._grants = AsyncBatcher.from_callable(self._check_batch, **options)
        self._initializing = asyncio.Semaphore(3)
        # A cache slot holds a committed history page, never a connection,
        # session or mutable ORM object. Each venue owns its eviction policy.
        self._inbox = lru_cache(maxsize=1024)(lambda *stamp: {})
        self._history = lru_cache(maxsize=1024)(lambda owner, reset, sequence: {})

    async def close(self):
        await self._snapshots.cache_close()
        await self._accounts.cache_close()
        await self._frames.stop()
        await self._grants.stop()
        self._owners.cache_clear()
        self._history.cache_clear()
        self._inbox.cache_clear()

    def stats(self):
        details = {}
        for key, reader in (("market", self._snapshots), ("account", self._accounts)):
            info = reader.cache_info()
            details[key] = dict(hits=info.hits, misses=info.misses, size=info.currsize, capacity=info.maxsize)
        return details

    async def market(self, now, symbol, timeframe, limit):
        return (await self.market_snapshot(now, symbol, timeframe, limit)).data

    async def market_snapshot(self, now, symbol, timeframe, limit) -> MarketSnapshot:
        tape = self.state.exchange_tape
        # A synthetic frame covers both seconds. A public commit can instead
        # happen *within* a second, after a reader saw the previous book.
        at = now - now % tape.tick
        return await self._snapshots(at, symbol, timeframe, limit, getattr(tape, "revision", 0))

    async def _market(self, now, symbol, timeframe, limit, _revision):
        with self.state.telemetry.operation("feed.market"):
            return MarketSnapshot(await _market_data(self.state, now, symbol, timeframe, limit))

    def invalidate(self, owner=None):
        """A notification is only an eviction hint. Each new second still reads PostgreSQL."""
        if owner is None:
            self._owners.cache_clear()
            self._history.cache_clear()
            self._inbox.cache_clear()
        else:
            self._owners(owner).stamp = object()

    async def granted(self, owner, sid):
        return await self._grants.process((owner, sid))

    async def _check_batch(self, identities):
        state = self.state
        async with state.db.session_factory() as db:
            return await access.stream_grants(db, state.exchange_instance, identities,
                                              touch=not getattr(state, "exchange_replica", False))

    async def _read_batch(self, requests):
        with self.state.telemetry.operation("feed.batch"):
            return await stream_views.frames(self.state, requests, self._history, self._inbox)

    async def account(self, owner, second, *, stream=False):
        stamp = self._owners(owner).stamp
        return await self._accounts(owner, second, stream, stamp)

    async def _account(self, owner, second, stream, _stamp):
        replica = getattr(self.state, "exchange_replica", False)
        if stream or replica:
            result = await self._frames.process((owner, second))
            if result is not None:
                return result
            if replica:
                raise APIError("wallet_unavailable", "Initialize this wallet on the primary first", 409)
        async with self._initializing:
            return await self._observe(owner, second)

    async def _observe(self, owner, second):
        state = self.state
        async with state.db.session_factory() as session:
            exchange = Exchange(session, owner, lambda: second, state.exchange_tape)
            with state.telemetry.operation("feed.account"):
                return await observed_portfolio(exchange, history_slot=self._history, include_user=True,
                                                inbox_slot=self._inbox)


async def _market_data(state, now, symbol, timeframe, limit):
    if timeframe not in TIMEFRAMES:
        raise APIError("invalid_timeframe", "Unknown candle interval")
    pair = resolve_pair(symbol) if symbol else None
    tape = state.exchange_tape
    # Sample the revision with the book for both direct and coalesced reads.
    # The cache key was computed before the async task started and may be older.
    revision = getattr(tape, "revision", 0)
    data = await tape.snapshot(now, pair, timeframe, limit)
    data["revision"] = revision
    if pair and data["detail"]["book"]["bids"]:
        quote = tape.frame(pair.symbol, data["time"]).quote
        data["detail"]["liquidation"] = liquidation_preview(quote.bid, quote.ask)
    data["rules"] = {
        "tick": tape.tick, "grant": str(GRANT), "spot_fee": str(SPOT_FEE), "futures_fee": str(FUTURES_FEE),
        "funding_rate": number(risk.funding_rate((data.get("detail") or {}).get("book"))),
        "risk_tiers": risk.tiers(), "funding_interval": FUNDING_INTERVAL,
        "quantity_step": str(QUANTITY_STEP), "leverages": LEVERAGES, "tickers": TICKERS,
        "premiums": {str(k): str(v) for k, v in PREMIUM_RATES.items()},
        "rates": {symbol: number(rate) for symbol, rate in RATES.items()},
    }
    return data
