"""Pure pricing checks independent of the database and market providers."""

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest

from fd_paper_trading.api.errors import APIError
from fd_paper_trading.marketdata.provider import Quote
from fd_paper_trading.paper_exchange import events, portfolio, risk, stress, valuation
from fd_paper_trading.paper_exchange.models import Trade, Wallet
from fd_paper_trading.paper_exchange.tape import Frame
from fd_paper_trading.paper_exchange.valuation import Snapshot, evaluate


def book(*sides, cross=False, mark="100"):
    frame = Frame(1, Decimal(mark), Quote("BTCUSDT", Decimal(99), Decimal(101)), {}, "local_synthetic")
    trades = [
        Trade(id=uuid4(), symbol="BTCUSDT", product="futures", quantity=Decimal(1), side=side,
              entry_price=Decimal(100), leverage=10, collateral=Decimal(10), status="ACTIVE",
              plan={"margin_mode": "cross" if cross else "isolated", "maintenance_rate": "0.005"})
        for side in sides
    ]
    wallet = Wallet(available=Decimal(500), funding=Decimal(20), sequence=4)
    return Snapshot(wallet, trades, [], [], [], {"BTCUSDT": frame})


def test_opening_capital_is_available_before_a_wallet_is_persisted():
    assert Wallet().initial_usdt == 10_000
    assert Wallet(initial_usdt=3_250).initial_usdt == 3_250


def test_cross_hedge_keeps_gross_exposures_and_counts_deferred_loss_once():
    sample = book("LONG", "SHORT", cross=True)
    sample.trades[0].plan["cross_offset"] = "25"
    result = stress.project(sample, 1, Decimal("-50"), {})
    [row] = result["rows"]
    assert Decimal(row["long"]) == Decimal(row["short"]) == 100
    assert Decimal(result["change"]) == 0
    assert Decimal(result["projected_cross"]["equity"]) == 495
    assert Decimal(result["projected"]) == 515
    assert Decimal(result["projected_cross"]["maintenance"]) == Decimal("0.5")
    assert sample.trades[0].plan["cross_offset"] == "25"
    assert sample.frames["BTCUSDT"].mark == 100


def test_isolated_warning_precedes_exit_and_repricing_uses_the_worker_boundary():
    sample = book("LONG")
    lot = sample.trades[0]
    warning = stress.project(sample, 1, Decimal("-9.5"), {})["rows"][0]
    assert warning["warnings"] == 1 and warning["breaches"] == 0
    # An adjusted margin of 10.45 puts the inclusive liquidation edge at 90.
    lot.plan.update(adjusted=True, trail_pct="3", extreme="100")
    lot.collateral = Decimal("10.45")
    assert stress.project(sample, 1, Decimal("20"), {})["rows"][0]["breaches"] == 0
    assert lot.plan["extreme"] == "100"  # No trailing stop updates on hypothetical prices.
    report = stress.project(sample, 1, Decimal("-10"), {})
    assert report["rows"][0]["breaches"] == 1
    frame = sample.frames["BTCUSDT"]
    assert events.check(lot, Frame(1, Decimal(90), frame.quote, {}, frame.source)) == "LIQUIDATED"
    assert risk.margin_warning(Decimal(125), Decimal(100))


def test_marks_obey_contract_precision_without_requiring_an_executable_tick():
    sample = book("LONG", mark="100.123456789123")
    changed = evaluate(sample, {"BTCUSDT": Decimal("1.23")})
    assert changed.marks["BTCUSDT"] == (Decimal("100.123456789123") * Decimal("1.0123")).quantize(Decimal("1e-12"))
    with pytest.raises(APIError, match="Scenario price"):
        evaluate(book("LONG", mark="0.000000000001"), {"BTCUSDT": Decimal("-99.99")})


@pytest.mark.parametrize("mark", ["NaN", "Infinity", "-1", "0", "1000000000000"])
def test_unpriceable_marks_never_turn_into_zero_exposure_or_default_funds(mark):
    sample = book("LONG", cross=True, mark=mark)
    for check in (lambda: stress.project(sample, 1, Decimal(1), {}),
                  lambda: risk.cross_pool(sample, sample.wallet, sample.trades, 1),
                  lambda: sample.frames["BTCUSDT"].require(1)):
        with pytest.raises(APIError) as error:
            check()
        assert error.value.code == "feed_stale"


@pytest.mark.parametrize("anomaly", ["crossed", "future", "stale"])
def test_anomalous_depth_freezes_the_same_cash_in_projection_and_command(anomaly):
    sample = book("LONG", cross=True)
    frame = sample.frames["BTCUSDT"]
    sample.frames["BTCUSDT"] = replace(
        frame, tradable=anomaly != "stale", at=2 if anomaly == "future" else 1,
        quote=replace(frame.quote, bid=frame.quote.ask) if anomaly == "crossed" else frame.quote,
    )
    report = stress.project(sample, 1, Decimal(1), {})
    pool = risk.cross_pool(sample, sample.wallet, sample.trades, 1)
    assert pool.stale and pool.free == Decimal(report["cross"]["spendable"]) == 0
    assert not report["positions"][0]["fresh"]
    with pytest.raises(APIError):
        sample.frames["BTCUSDT"].require(1)


def test_shared_valuation_prices_each_position_once_per_distinct_scenario(monkeypatch):
    sample = book("LONG", "SHORT", cross=True)
    sample.wallet.net_flow = Decimal(0)
    calls = []
    price = valuation.futures_value

    def track(trade, mark):
        calls.append((trade.id, mark))
        return price(trade, mark)

    monkeypatch.setattr(valuation, "futures_value", track)
    monkeypatch.setattr(risk, "futures_value", track)
    portfolio.project("local_synthetic", sample, 1, None, None, positions_only=True)
    assert len(calls) == len(set(calls)) == 2
    calls.clear()
    stress.project(sample, 1, Decimal(0), {})
    assert len(calls) == len(set(calls)) == 2
    calls.clear()
    stress.project(sample, 1, Decimal(-10), {})
    assert len(calls) == len(set(calls)) == 4
