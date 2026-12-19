from dataclasses import asdict
from decimal import Decimal

import pytest

from fd_paper_trading.marketdata.twelve_data_xau_fixture import (
    SyntheticGoldFrame,
    TwelveDataXauFixture,
)

# Hand-written numbers and UTC instants, not a capture or a provider price.
T0 = 1_800_000_000
RAW = (
    '{"event":"price","symbol":"XAU/USD","currency":"USD",'
    '"currency_base":"Gold Spot","currency_quote":"US Dollar","type":"Physical Currency",'
    '"timestamp":1800000000,"price":987.654321012345,"bid":987.65,"ask":987.66}'
)


def raw(source=T0, price="987.654321012345"):
    return RAW.replace(str(T0), str(source)).replace("987.654321012345", price)


def frame(source=T0, received=T0 + 1, *, delivery="realtime", delay=0, payload=None):
    return SyntheticGoldFrame(
        payload=raw(source) if payload is None else payload,
        received_at_utc=received,
        simulated_delivery=delivery,
        declared_delay_seconds=delay,
    )


def test_exact_official_shape_returns_only_an_explicitly_synthetic_reference():
    feed = TwelveDataXauFixture()
    assert feed.view(now_utc=T0).freshness == "unavailable"
    assert feed.accept_synthetic(frame())
    view = feed.view(now_utc=T0 + 2)
    assert view.freshness == "fresh"
    assert view.market_session == "unknown"
    assert view.executable is False
    quote = view.quote
    assert quote.source == "twelve_data_ws_fixture"
    assert quote.source_symbol == "XAU/USD"
    assert quote.quote_currency == "USD" and quote.base_unit == "troy_ounce"
    assert quote.provenance == "synthetic"
    assert quote.kind == "indicative"
    assert quote.simulated_delivery == "realtime" and quote.declared_delay_seconds == 0
    assert (quote.source_at_utc, quote.received_at_utc) == (T0, T0 + 1)
    assert quote.price == Decimal("987.654321012345")
    assert {"bid", "ask", "mark"}.isdisjoint(asdict(quote))


def test_price_event_can_omit_its_optional_bid_ask_without_changing_read_only_meaning():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame(payload=RAW.replace(',"bid":987.65,"ask":987.66', "")))
    view = feed.view(now_utc=T0 + 1)
    assert view.quote.price == Decimal("987.654321012345")
    assert view.quote.kind == "indicative" and not view.executable


def test_declared_delayed_mode_is_distinct_from_stale_and_never_live():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame(received=T0 + 605, delivery="delayed", delay=600))
    view = feed.view(now_utc=T0 + 630)
    assert view.freshness == "fresh"
    assert view.quote.provenance == "synthetic"
    assert view.quote.simulated_delivery == "delayed" and view.quote.declared_delay_seconds == 600
    assert feed.view(now_utc=T0 + 631).freshness == "stale"  # source is stale, receipt is not
    assert not view.executable


def test_old_tick_unknown_session_and_duplicate_that_does_not_refresh():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame())
    assert feed.view(now_utc=T0 + 30).freshness == "fresh"
    assert feed.view(now_utc=T0 + 31).freshness == "stale"
    assert not feed.accept_synthetic(frame(received=T0 + 31))
    assert not feed.accept_synthetic(frame(T0 - 10, T0 + 32))
    view = feed.view(now_utc=T0 + 32)
    assert view.quote.received_at_utc == T0 + 1
    assert view.market_session == "unknown" and view.freshness == "stale"
    assert feed.accept_synthetic(frame(T0 + 33, T0 + 34))
    assert feed.view(now_utc=T0 + 34).freshness == "fresh"


def test_disconnect_reconnect_waits_for_newly_publishable_frame_not_buffered_price():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame())
    feed.disconnect()
    assert feed.view(now_utc=T0 + 2).reason == "disconnected"
    with pytest.raises(ValueError):
        feed.accept_synthetic(frame(T0 + 2, T0 + 3))
    feed.reconnect(at_utc=T0 + 4)
    assert feed.view(now_utc=T0 + 4).freshness == "stale"
    assert not feed.accept_synthetic(frame(T0 + 3, T0 + 5))
    assert feed.view(now_utc=T0 + 5).reason == "awaiting_new_price"
    assert feed.accept_synthetic(frame(T0 + 5, T0 + 6))
    view = feed.view(now_utc=T0 + 6)
    assert view.freshness == "fresh" and view.market_session == "unknown" and not view.executable


def test_delayed_recovery_uses_simulated_publication_time_not_exchange_open():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame(received=T0 + 601, delivery="delayed", delay=600))
    feed.disconnect()
    feed.reconnect(at_utc=T0 + 605)
    assert not feed.accept_synthetic(frame(T0 + 3, T0 + 607, delivery="delayed", delay=600))
    assert feed.accept_synthetic(frame(T0 + 5, T0 + 609, delivery="delayed", delay=600))
    view = feed.view(now_utc=T0 + 610)
    assert view.freshness == "fresh" and view.market_session == "unknown" and not view.executable


def test_no_producer_state_or_heartbeat_refreshes_price_and_clock_rewind_fails_closed():
    feed = TwelveDataXauFixture()
    feed.accept_synthetic(frame())
    with pytest.raises(ValueError):
        feed.accept_synthetic(frame(received=T0 + 29, payload='{"event":"heartbeat"}'))
    with pytest.raises(ValueError):
        feed.accept_synthetic(frame(received=T0 + 30, payload='{"event":"subscribe-status","status":"ok"}'))
    assert feed.view(now_utc=T0 + 31).freshness == "stale"
    rewound = feed.view(now_utc=T0 + 2)
    assert rewound.freshness == "unavailable" and rewound.quote is None
    with pytest.raises(ValueError):
        feed.accept_synthetic(frame(T0 + 30, T0))


@pytest.mark.parametrize(
    "payload",
    [
        RAW.replace("XAU/USD", "XAU/EUR"),
        RAW.replace('"currency":"USD"', '"currency":"USDT"'),
        RAW.replace('"currency_base":"Gold Spot"', '"currency_base":"Gram Gold"'),
        RAW.replace('"type":"Physical Currency"', '"type":"Futures"'),
        RAW.replace('"symbol":"XAU/USD",', ""),
        RAW.replace('"timestamp":1800000000,', ""),
        RAW.replace('"timestamp":1800000000', '"timestamp":1800000000000'),
        RAW.replace('"timestamp":1800000000', '"timestamp":"1800000000"'),
        RAW.replace('"timestamp":1800000000', '"timestamp":true'),
        RAW.replace('"price":987.654321012345', '"price":"987.654321012345"'),
        RAW.replace('"price":987.654321012345', '"price":NaN'),
        RAW.replace('"price":987.654321012345', '"price":Infinity'),
        RAW.replace('"price":987.654321012345', '"price":true'),
        RAW.replace('"price":987.654321012345', '"price":0'),
        RAW.replace('"price":987.654321012345', '"price":-15'),
        RAW.replace('"price":987.654321012345', '"price":1e10000000'),
        RAW.replace('"price":987.654321012345', '"price":1e99999999999999999999999999999'),
        RAW.replace('"price":987.654321012345', '"price":987.6543210123456'),
        RAW.replace('"price":987.654321012345', '"price":1,"price":2'),
        RAW.replace(',"ask":987.66', ''),
        RAW.replace('"ask":987.66', '"ask":987.60'),
        RAW[:-1] + ',"market_session":"open"}',
        "",
        "[]",
        " " * 4097 + RAW,
    ],
)
def test_malformed_or_out_of_contract_inputs_cannot_replace_a_quote(payload):
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame())
    with pytest.raises(ValueError):
        feed.accept_synthetic(frame(T0 + 1, T0 + 2, payload=payload))
    assert feed.view(now_utc=T0 + 2).quote.source_at_utc == T0


@pytest.mark.parametrize(
    "received,delivery,delay",
    [
        (T0 - 1, "realtime", 0),
        (True, "realtime", 0),
        (T0 + 1, "realtime", 1),
        (T0 + 1, "delayed", 0),
        (T0 + 1, "delayed", 600),
        (T0 + 10, "unknown", 0),
        (T0 + 10, "delayed", True),
    ],
)
def test_source_and_receipt_clocks_and_mode_cannot_be_implicitly_inferred(received, delivery, delay):
    with pytest.raises(ValueError):
        TwelveDataXauFixture().accept_synthetic(frame(received=received, delivery=delivery, delay=delay))


def test_read_only_adapter_has_no_plain_raw_or_implicit_live_entry():
    with pytest.raises(TypeError):
        TwelveDataXauFixture().accept_synthetic(RAW)


def test_receipt_clock_cannot_reorder_newer_source_value():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame(received=T0 + 5))
    assert not feed.accept_synthetic(frame(T0 + 1, T0 + 4))
    assert feed.view(now_utc=T0 + 5).quote.source_at_utc == T0


def test_late_new_frame_cannot_make_recovered_display_fresh_until_next_valid_tick():
    feed = TwelveDataXauFixture()
    feed.disconnect()
    feed.reconnect(at_utc=T0 + 1)
    assert feed.accept_synthetic(frame(T0 + 2, T0 + 40))
    assert feed.view(now_utc=T0 + 40).freshness == "stale"
    assert feed.accept_synthetic(frame(T0 + 41, T0 + 42))
    assert feed.view(now_utc=T0 + 42).freshness == "fresh"


def test_normal_recovery_retains_reconnect_cutoff_after_first_delayed_price():
    feed = TwelveDataXauFixture()
    assert feed.accept_synthetic(frame())
    feed.disconnect()
    feed.reconnect(at_utc=T0 + 15)
    # Observed before reconnect but published by this delayed mode at +18.
    assert feed.accept_synthetic(frame(T0 + 4, T0 + 19, delivery="delayed", delay=14))
    kept = feed.view(now_utc=T0 + 19)
    assert kept.freshness == "fresh"

    # At the delivery-mode switch, an ordinary buffered realtime price is
    # already older than the session even though it arrived after that quote.
    assert not feed.accept_synthetic(frame(T0 + 10, T0 + 20, payload=raw(T0 + 10, "987.66")))
    assert feed.view(now_utc=T0 + 20).quote == kept.quote
    assert feed.accept_synthetic(frame(T0 + 21, T0 + 22, payload=raw(T0 + 21, "987.67")))
    recovered = feed.view(now_utc=T0 + 22)
    assert recovered.freshness == "fresh" and recovered.quote.source_at_utc == T0 + 21
    assert recovered.quote.price == Decimal("987.67")
    assert recovered.market_session == "unknown" and not recovered.executable


@pytest.mark.parametrize("reconnect", [False, True])
def test_shorter_delay_never_rolls_back_last_accepted_publication(reconnect):
    feed = TwelveDataXauFixture()
    if reconnect:
        feed.disconnect()
        feed.reconnect(at_utc=T0 + 15)
    assert feed.accept_synthetic(frame(T0 + 4, T0 + 19, delivery="delayed", delay=14))
    kept = feed.view(now_utc=T0 + 19)

    # Both candidate source time and receipt time advanced. Publication at
    # +16 is still newer than reconnect, but older than the accepted +18.
    assert not feed.accept_synthetic(frame(T0 + 13, T0 + 20, delivery="delayed", delay=3))
    assert feed.view(now_utc=T0 + 20).quote == kept.quote
    assert feed.accept_synthetic(frame(T0 + 16, T0 + 21, delivery="delayed", delay=4))
    recovered = feed.view(now_utc=T0 + 21)
    assert recovered.freshness == "fresh" and recovered.quote.source_at_utc == T0 + 16
    assert not recovered.executable
