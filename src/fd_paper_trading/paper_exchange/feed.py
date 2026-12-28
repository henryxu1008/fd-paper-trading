"""Coalesced public snapshots and private valuations, scoped to a single venue."""

from dataclasses import dataclass
from functools import cached_property, lru_cache

import orjson
from async_lru import alru_cache

from ..errors import APIError
from . import risk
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

    def private_text(self, account: dict, *, delta: bool) -> str:
        # Private fields are assembled per socket and never stored on this object.
        if delta:
            message = {"account_delta": {k: v for k, v in account.items() if k != "history"}}
        else:
            message = {"account": account}
        return orjson.dumps({"market": self._fragment, **message}).decode()


class ExchangeFeed:
    """One in-flight market read per subscription and one valuation per owner per second."""

    def __init__(self, state):
        self.state = state
        # Each venue owns both caches. Only immutable response data is shared.
        self._snapshots = alru_cache(maxsize=128, ttl=state.exchange_tape.tick)(self._market)
        self.account = alru_cache(maxsize=256, ttl=1)(self._account)
        # A cache slot holds a committed history page, never a connection,
        # session or mutable ORM object. Each venue owns its eviction policy.
        self._inbox = lru_cache(maxsize=1024)(lambda *stamp: {})
        self._history = lru_cache(maxsize=1024)(lambda owner, reset, sequence: {})

    async def close(self):
        await self._snapshots.cache_close()
        await self.account.cache_close()
        self._history.cache_clear()
        self._inbox.cache_clear()

    def stats(self):
        details = {}
        for key, reader in (("market", self._snapshots), ("account", self.account)):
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

    async def _account(self, owner, second):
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
