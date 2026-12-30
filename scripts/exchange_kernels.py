"""Offline CPU baselines for matching, risk, public statistics and simulated copying. No database or feeds."""

import argparse
import heapq
import json
import platform
import statistics
import timeit
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from fd_paper_trading.marketdata.provider import Quote
from fd_paper_trading.paper_exchange import copy_contracts, order_book
from fd_paper_trading.paper_exchange.day_window import COUNT, STEP, DayWindow, reference_stats
from fd_paper_trading.paper_exchange.matching import walk
from fd_paper_trading.paper_exchange.models import CopyPlan, Trade, Wallet
from fd_paper_trading.paper_exchange.tape import Frame
from fd_paper_trading.paper_exchange.valuation import Snapshot


def matching_workloads():
    symbol, now = "BTCUSDT", 1_800_000_000
    levels = [dict(price=str(101 + i), quantity="6.275") for i in range(12)]
    frame = Frame(now, Decimal(100), Quote(symbol, Decimal(99), Decimal(101), now),
                  {"asks": levels}, "public")
    trades = [
        Trade(id=UUID(int=i), product="spot" if i % 2 else "futures",
              side="BUY" if i % 2 else "LONG", symbol=symbol, status="PENDING",
              limit_price=Decimal(112 + i % 4), quantity=Decimal(1), created_at=now - 2,
              plan={"queued_at_sequence": i})
        for i in range(100, 0, -1)
    ]
    book = Snapshot(Wallet(), trades, [], [], [], {symbol: frame})
    expected = [i for remainder in (3, 2, 1, 0) for i in range(1, 101) if i % 4 == remainder]

    def match():
        wallet = Wallet()
        queue = []
        for row in trades:
            heapq.heappush(queue, (order_book.priority(row, now, "MATCH"), row))
        fills = []
        while queue:
            _, row = heapq.heappop(queue)
            fill = walk(wallet, frame, True, order_book.visible(row), row.limit_price)
            if fill.filled_quantity:
                fills.append((row.id.int, fill.filled_quantity))
        # Price/FIFO order, one partial, no replenishment or excess fill.
        assert [key for key, _ in fills] == expected[:76]
        assert fills[-1][1] == Decimal("0.300")
        assert sum(qty for _, qty in fills) == Decimal("75.300")
        assert len(wallet.liquidity[symbol + ":ask"]["sizes"]) == 12

    def project():
        rows = order_book.project(book, now, "public")[symbol]["queue"]
        assert len(rows) == 100 and rows[-1]["ahead"] == "99"
        assert rows[0]["id"] == str(UUID(int=expected[0]))

    return {"matching_100": match, "book_projection_100": project}


def practice_workloads():
    # A whole refresh (12 perpetual references and 4 price-only FX pairs),
    # not one per visitor. The publisher and database are outside this timer.
    now = 1_800_000_000
    windows = [
        [dict(time=now - (COUNT - i) * STEP, open="100", high="103", low="98",
              close="101", volume=None if symbol >= 12 else 0.5) for i in range(COUNT)]
        for symbol in range(16)
    ]

    def statistics_refresh():
        rows = [reference_stats(DayWindow.from_bars(bars, now), now) for bars in windows]
        assert all(r["change_pct"] == 1 and r["statistics"]["status"] == "ready" for r in rows)
        assert sum(r["volume"] is None for r in rows) == 4 and rows[0]["volume"] == 48

    symbol = "BTCUSDT"
    lots = {str(i): copy_contracts.opened(symbol, "LONG" if i % 2 else "SHORT", 5,
                                         Decimal(".01"), Decimal(50000), now)[0] for i in range(8)}
    plan = CopyPlan(symbol=symbol, spec={"contracts": lots}, cash=Decimal(10))
    copy_contracts.update(plan, lots)

    def contract_marks():
        mark = Decimal("50050")
        rows = copy_contracts.summary(plan, mark)
        assert len(rows) == 8 and all(r["liquidation_price"] for r in rows)
        assert sum((Decimal(r["equity"]) for r in rows), plan.cash) == copy_contracts.value(plan, mark)

    return {"reference_windows_16x96": statistics_refresh, "copy_contract_marks_8": contract_marks}


def measure(workload, samples):
    for _ in range(3):
        workload()
    times = timeit.repeat(workload, repeat=samples, number=1)
    p95 = statistics.quantiles(times, n=20, method="inclusive")[18]
    return {"p50_ms": round(statistics.median(times) * 1000, 4), "p95_ms": round(p95 * 1000, 4)}


def main():
    from exchange_batch import batch_id
    from exchange_resilience import VENUE, checkout_revision
    from risk_kernel import workloads as risk_workloads

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=60)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.samples < 20 or not __debug__:
        parser.error("Use at least 20 samples and enable Python assertions")
    batch = batch_id()
    revision = checkout_revision() if batch else None
    workloads = {**matching_workloads(), **risk_workloads(), **practice_workloads()}
    report = {
        "batch": batch, "revision": revision, "scope": "offline", "source": VENUE,
        "platform": platform.system(), "python": platform.python_version(), "samples": args.samples,
        "workloads": {name: measure(fn, args.samples) for name, fn in workloads.items()},
    }
    if revision and checkout_revision() != revision:
        parser.error("Checkout changed while measuring")
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        args.report.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
