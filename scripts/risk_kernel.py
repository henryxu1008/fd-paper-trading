"""Synthetic, immutable inputs for the wallet and scenario CPU baselines."""

from collections.abc import Callable
from decimal import Decimal
from uuid import UUID

from fd_paper_trading.marketdata.provider import Quote
from fd_paper_trading.paper_exchange import portfolio, stress, valuation
from fd_paper_trading.paper_exchange.models import Trade, Wallet
from fd_paper_trading.paper_exchange.tape import SYNTHETIC, Frame


def workloads() -> dict[str, Callable[[], None]]:
    """50 hedged BTC legs and 50 directional ETH legs, all cross at 100x."""
    frames = {}
    lots = []
    now = 1_700_000_000
    for symbol, mark in (("BTCUSDT", Decimal(1000)), ("ETHUSDT", Decimal(200))):
        quote = Quote(symbol, mark - 1, mark + 1, now)
        frames[symbol] = Frame(now, mark, quote, {}, SYNTHETIC.name)
        for leg in range(50):
            side = "SHORT" if symbol == "BTCUSDT" and leg % 2 else "LONG"
            lots.append(Trade(id=UUID(int=len(lots) + 1), symbol=symbol, side=side, status="ACTIVE",
                              product="futures", entry_price=mark, leverage=100, quantity=Decimal(1),
                              collateral=mark / 100, fee=Decimal(0), created_at=now,
                              plan={"maintenance_rate": "0.005", "margin_mode": "cross", "position_mode": "hedge"}))
    wallet = Wallet(sequence=100, available=Decimal(10_000), funding=Decimal(50), net_flow=Decimal(0))
    book = valuation.Snapshot(wallet, lots, [], [], [], frames)

    def project_wallet():
        data = portfolio.project(SYNTHETIC.name, book, now, None, None, positions_only=True)
        assert len(data["active"]) == 100 and Decimal(data["equity"]) == 10_650
        assert Decimal(data["risk"]["portfolio_margin"]) == 810
        assert Decimal(data["risk"]["spendable"]) == 9_790

    def project_stress():
        data = stress.project(book, now, Decimal(-10), {"BTCUSDT": Decimal(10)})
        assert len(data["positions"]) == 100 and Decimal(data["change"]) == -1000
        assert Decimal(data["gross"]) == 60_000 and Decimal(data["linear_net"]) == 10_000
        assert Decimal(data["cross"]["stress_reserve"]) == 510
        assert Decimal(data["projected_cross"]["equity"]) == 9_600

    return {"risk_portfolio_100": project_wallet, "risk_stress_100": project_stress}
