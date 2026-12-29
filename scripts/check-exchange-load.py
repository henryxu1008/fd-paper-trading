"""Compare synthetic market snapshots and optionally gate the same checkout's recovery drill."""

import argparse
import asyncio
import json
from math import ceil
from pathlib import Path
from time import perf_counter, time
from types import SimpleNamespace

from pydantic import ValidationError

from exchange_batch import batch_id
from exchange_release import CASES, FANOUT, ROUNDS, SAMPLES, Drill, GateError, evaluate, require
from exchange_resilience import VENUE, CheckoutError, checkout_revision
from fd_paper_trading.paper_exchange.feed import ExchangeFeed, _market_data
from fd_paper_trading.paper_exchange.tape import SYNTHETIC
from fd_paper_trading.paper_exchange.telemetry import Telemetry

START = 1_797_840_082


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
        detail = result["detail"]
        require(result["time"] == at and result["source"] == VENUE and detail["symbol"] == symbol
                and detail["timeframe"] == "1m" and len(detail["candles"]) == 240
                and detail["book"]["asks"] and detail["book"]["bids"], "snapshot_shape")
        return result

    try:
        snapshots = []
        for n in range(ROUNDS):
            at = START + n * SYNTHETIC.tick
            values = await asyncio.gather(*(fetch(at, symbols[i % len(symbols)]) for i in range(FANOUT)))
            snapshots.extend(values)
        stats = feed.stats()["market"]
        reads = stats["misses"] if cached else len(times)
        if cached:
            require(reads == len(symbols) * ROUNDS and stats["hits"] + reads == len(times), "cache_hits")
        return {"snapshots": reads, "requests": len(times),
                "p95_ms": round(sorted(times)[ceil(len(times) * .95) - 1], 2)}, snapshots
    finally:
        await feed.close()


async def measure(repeats):
    state = SimpleNamespace(exchange_tape=SYNTHETIC, telemetry=Telemetry())
    trials = []
    try:
        # Exclude lazy calendar and deterministic daily price series initialization.
        for symbol in CASES["four"]:
            await _market_data(state, START, symbol, "1m", 240)
        for _ in range(repeats):
            trial = []
            for symbols in CASES.values():
                cold, expected = await probe(state, symbols, False)
                shared, actual = await probe(state, symbols, True)
                require(actual == expected, "snapshot_mismatch")
                trial.append(dict(symbols=len(symbols), concurrent=FANOUT, direct=cold, coalesced=shared))
                del actual, expected
            trials.append(trial)
        return trials
    finally:
        state.telemetry.provider.shutdown()


def _unique_fields(pairs):
    record = dict(pairs)
    require(len(record) == len(pairs), "duplicate_evidence_fields")
    return record


def release_report(path):
    report = dict(scope="offline", source=VENUE, version="6.0")
    try:
        release = report["release"] = checkout_revision()
        require(path.is_file() and path.stat().st_size <= 128 * 1024, "drill_unavailable")
        drill = Drill.model_validate(json.loads(path.read_bytes(), object_pairs_hook=_unique_fields))
        require(drill.batch == batch_id(), "drill_batch_mismatch")
        drill.verify(release, int(time()))
        trials = asyncio.run(measure(SAMPLES))
        evaluated = evaluate(drill, trials, release, int(time()))
        require(checkout_revision() == release, "checkout_changed")
        report.update(evaluated)
    except (GateError, CheckoutError) as exc:
        report["failures"] = [str(exc)]
    except ValidationError as exc:
        # Untrusted or malformed evidence must not be echoed into an artifact.
        report["failures"] = ["invalid_" + exc.title.lower()]
    except (OSError, ValueError, RecursionError):
        report["failures"] = ["unreadable_evidence_or_budget"]
    return dict(report, at=int(time()), passed=not report["failures"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drill", type=Path, help="Offline V6.0 recovery JSON for this exact checkout")
    parser.add_argument("--report", type=Path, help="Create a new aggregate offline acceptance JSON")
    args = parser.parse_args()
    if not args.drill and not args.report:
        for case in asyncio.run(measure(1))[0]:
            print(json.dumps(case))
        return
    if not args.drill or not args.report:
        parser.error("Specify both --drill and --report to perform offline release checks")
    result = release_report(args.drill)
    with args.report.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps(result, allow_nan=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
