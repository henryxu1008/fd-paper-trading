"""Repeatable cache comparison for the actual market snapshot path. No sockets or accounts."""

import asyncio
import json
from math import ceil
from time import perf_counter
from types import SimpleNamespace

from fd_paper_trading.paper_exchange.feed import ExchangeFeed, _market_data
from fd_paper_trading.paper_exchange.tape import SYNTHETIC
from fd_paper_trading.paper_exchange.telemetry import Telemetry

START = 1_797_840_082
FANOUT = 32
ROUNDS = 8


async def probe(state, symbols, cached):
    feed = ExchangeFeed(state)
    times = []

    async def fetch(at, symbol):
        start = perf_counter()
        if cached:
            result = await feed.market(at, symbol, "1m", 240)
        else:
            result = await _market_data(state, at, symbol, "1m", 240)
        times.append(1000 * (perf_counter() - start))
        assert result["time"] == at and result["detail"]["symbol"] == symbol
        return result["detail"]["book"]["asks"][0]["price"]

    try:
        prices = []
        for n in range(ROUNDS):
            at = START + n * SYNTHETIC.tick
            values = await asyncio.gather(*(fetch(at, symbols[i % len(symbols)]) for i in range(FANOUT)))
            prices.extend(values)
        stats = feed.stats()["market"]
        reads = stats["misses"] if cached else len(times)
        if cached:
            assert reads == len(symbols) * ROUNDS and stats["hits"] + reads == len(times)
        return {"snapshots": reads, "requests": len(times),
                "p95_ms": round(sorted(times)[ceil(len(times) * .95) - 1], 2)}, prices
    finally:
        await feed.close()


async def main():
    state = SimpleNamespace(exchange_tape=SYNTHETIC, telemetry=Telemetry())
    try:
        for symbols in (["BTCUSDT"], ["BTCUSDT", "ETHUSDT", "LTCUSDT", "SOLUSDT"]):
            # Exclude lazy calendar and deterministic daily price series initialization.
            for symbol in symbols:
                await _market_data(state, START, symbol, "1m", 240)
            cold, expected = await probe(state, symbols, False)
            shared, actual = await probe(state, symbols, True)
            assert actual == expected
            print(json.dumps({"symbols": len(symbols), "concurrent": FANOUT,
                              "direct": cold, "coalesced": shared}))
    finally:
        state.telemetry.provider.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
