from decimal import ROUND_DOWN, Decimal, localcontext

import pytest

from fd_paper_trading.isolated_contract import (
    IsolatedPosition,
    closing_pnl,
    is_liquidatable,
    liquidation_price,
    opening_amounts,
    unrealized_pnl,
)

D = Decimal


def position(**overrides):
    return IsolatedPosition(
        **({
            "side": "long",
            "quantity": D("0.4"),
            "entry_price": D("50000"),
            "leverage": 10,
            "open_fee_rate": D("0.0005"),
            "maintenance_margin_rate": D("0.004"),
        } | overrides)
    )


@pytest.mark.parametrize(
    "side,mark,close_fee,net",
    [
        ("long", "52000", "10.40", "779.60"),
        ("short", "48000", "9.60", "780.40"),
    ],
)
def test_open_mark_close_are_in_one_quote_currency(side, mark, close_fee, net):
    p = position(side=side)
    opening = opening_amounts(p)
    assert opening.initial_margin == D("2000")
    assert opening.open_fee == D("10")
    assert opening.required_collateral == D("2010")
    assert unrealized_pnl(p, D(mark)) == D("800")

    closing = closing_pnl(p, D(mark), close_fee_rate=D("0.0005"))
    assert closing.gross_pnl == D("800")
    assert closing.open_fee == D("10")
    assert closing.close_fee == D(close_fee)
    assert closing.realized_pnl == D(net)


@pytest.mark.parametrize("side,mark,net", [("long", "48000", "-819.60"), ("short", "52000", "-820.40")])
def test_adverse_move_reverses_gross_sign_and_never_turns_fees_into_credit(side, mark, net):
    p = position(side=side)
    assert unrealized_pnl(p, D(mark)) == D("-800")
    assert closing_pnl(p, D(mark), close_fee_rate=D("0.0005")).realized_pnl == D(net)


def test_break_even_mark_is_zero_only_before_fees():
    p = position()
    assert unrealized_pnl(p, p.entry_price) == 0
    assert closing_pnl(p, p.entry_price, close_fee_rate=D("0.0002")).realized_pnl == D("-14")
    no_open_fee = position(open_fee_rate=D("0"))
    assert closing_pnl(no_open_fee, no_open_fee.entry_price, close_fee_rate=D("0")).realized_pnl == 0


@pytest.mark.parametrize(
    "side,entry,threshold,safe,unsafe",
    [
        ("long", "124.5", "100", "100.000000000001", "99.999999999999"),
        ("short", "100.4", "120", "119.999999999999", "120.000000000001"),
    ],
)
def test_liquidation_compares_exact_boundary_and_includes_equality(side, entry, threshold, safe, unsafe):
    p = position(side=side, entry_price=D(entry), leverage=5)
    assert liquidation_price(p) == D(threshold)
    assert not is_liquidatable(p, D(safe))
    assert is_liquidatable(p, D(threshold))
    assert is_liquidatable(p, D(unsafe))


def test_mark_notional_maintenance_is_not_upstream_entry_notional_approximation():
    long = position()
    short = position(side="short")
    assert D("45180.72289") < liquidation_price(long) < D("45180.72290")
    assert not is_liquidatable(long, D("45200"))
    assert not is_liquidatable(long, D("45180.73"))
    assert is_liquidatable(long, D("45180.72"))
    assert D("54780.87649") < liquidation_price(short) < D("54780.87650")
    assert not is_liquidatable(short, D("54780.87"))
    assert is_liquidatable(short, D("54780.88"))


def test_one_times_long_has_no_positive_liquidation_price_but_short_does():
    long = position(leverage=1)
    short = position(side="short", leverage=1)
    assert liquidation_price(long) is None
    assert not is_liquidatable(long, D("0.000000000001"))
    assert D("99601.59") < liquidation_price(short) < D("99601.60")


def test_liquidation_requires_no_expected_close_fee_and_excludes_paid_open_fee():
    no_fee = position(open_fee_rate=D("0"))
    fee = position(open_fee_rate=D("0.10"))
    assert liquidation_price(no_fee) == liquidation_price(fee)
    assert is_liquidatable(no_fee, D("45180.72")) == is_liquidatable(fee, D("45180.72"))
    assert opening_amounts(fee).required_collateral > opening_amounts(no_fee).required_collateral


def test_caller_decimal_context_does_not_change_calculations():
    p = position(leverage=3)
    mark = D("42123.12345678")
    before = (
        opening_amounts(p), closing_pnl(p, mark, close_fee_rate=D("0.0003")),
        liquidation_price(p), is_liquidatable(p, mark), unrealized_pnl(p, mark),
    )
    with localcontext() as caller:
        caller.prec = 2
        caller.rounding = ROUND_DOWN
        assert before == (
            opening_amounts(p), closing_pnl(p, mark, close_fee_rate=D("0.0003")),
            liquidation_price(p), is_liquidatable(p, mark), unrealized_pnl(p, mark),
        )
        assert caller.prec == 2 and caller.rounding == ROUND_DOWN


@pytest.mark.parametrize(
    "overrides",
    [
        {"side": "buy"},
        {"quantity": D("0")},
        {"quantity": D("-0.4")},
        {"quantity": 0.4},
        {"quantity": D("NaN")},
        {"quantity": D("0.0000000000001")},
        {"entry_price": D("0")},
        {"entry_price": D("Infinity")},
        {"entry_price": D("1E+12")},
        {"leverage": True},
        {"leverage": D(10)},
        {"leverage": 0},
        {"leverage": 101},
        {"open_fee_rate": D("-0.2")},
        {"open_fee_rate": D("1")},
        {"open_fee_rate": "0.001"},
        {"maintenance_margin_rate": D("-0.1")},
        {"maintenance_margin_rate": D("0.1")},
        {"maintenance_margin_rate": D("0.11")},
    ],
)
def test_rejects_unsupported_or_immediately_liquidatable_positions(overrides):
    with pytest.raises(ValueError):
        position(**overrides)


@pytest.mark.parametrize("bad", [D("-1"), D("0"), D("sNaN"), D("Infinity"), "48000", 48000.0])
def test_invalid_supply_prices_do_not_become_harmless_zero_or_implicit_values(bad):
    p = position()
    with pytest.raises(ValueError):
        unrealized_pnl(p, bad)
    with pytest.raises(ValueError):
        is_liquidatable(p, bad)
    with pytest.raises(ValueError):
        closing_pnl(p, bad, close_fee_rate=D("0.001"))


@pytest.mark.parametrize("bad", [D("-0.1"), D("1"), D("NaN"), 0.0])
def test_invalid_close_fee_does_not_become_rebate_or_implicit_value(bad):
    with pytest.raises(ValueError):
        closing_pnl(position(), D("50000"), close_fee_rate=bad)


def test_trigger_matches_exact_rational_equity_including_large_inputs():
    from fractions import Fraction

    for side in ("long", "short"):
        direction = 1 if side == "long" else -1
        for leverage, rate in [(1, "0.004"), (3, "0"), (10, "0.004"), (100, "0.0099")]:
            p = position(
                side=side, leverage=leverage, maintenance_margin_rate=D(rate),
                entry_price=D("999999999999.123456789012"), quantity=D("1.000000000001"),
            )
            q, entry = Fraction(p.quantity), Fraction(p.entry_price)
            exact_margin = entry * q / p.leverage
            for sample in ("0.000000000001", "666666666666.111111111111", str(p.entry_price)):
                mark = Fraction(sample)
                equity = exact_margin + direction * (mark - entry) * q
                maintenance = mark * q * Fraction(p.maintenance_margin_rate)
                assert is_liquidatable(p, D(sample)) == (equity <= maintenance)
