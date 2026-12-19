"""All inputs are hand-written JSON fixtures, never captured provider data."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from fd_paper_trading.marketdata.kraken_spot_fixture import (
    SOURCE, SYMBOL, KrakenSpotFixture, spot_subscription_messages,
)

_BASE = datetime(2026, 1, 8, tzinfo=UTC)
_HEARTBEAT = '{"channel":"heartbeat"}'


def ts(seconds: float) -> datetime:
    return _BASE + timedelta(seconds=seconds)


def timestamp(seconds: float) -> str:
    return ts(seconds).isoformat().replace("+00:00", "Z")


def system(mode: str = "online", connection_id: int = 101) -> str:
    return json.dumps({
        "channel": "status", "type": "update",
        "data": [{"system": mode, "api_version": "v2", "connection_id": connection_id, "version": "offline-fixture"}],
    })


def instrument(status: str = "online", kind: str = "snapshot", *, target: bool = True) -> str:
    return json.dumps({
        "channel": "instrument", "type": kind, "data": {"assets": [], "pairs": [
            {"symbol": SYMBOL, "base": "BTC", "quote": "USDT", "status": status}
        ] if target else [{"symbol": "BTC/USD", "base": "BTC", "quote": "USD", "status": "online"}]},
    })


def ticker(at: float, kind: str = "snapshot", *, bid="49999.10000013", ask="50000.00000029", symbol=SYMBOL) -> str:
    # Numeric literals simulate provider JSON. Do not convert through float.
    return (
        '{"channel":"ticker","type":"' + kind + '","data":[{"symbol":"' + symbol
        + '","timestamp":"' + timestamp(at) + '","bid":' + bid + ',"ask":' + ask
        + ',"bid_qty":0.1,"ask_qty":0.2,"last":50003}]}'
    )


def start(adapter: KrakenSpotFixture, base: float = 0, server: int = 101) -> int:
    generation = adapter.connected(ts(base))
    assert adapter.received(generation, system(connection_id=server), ts(base + 0.1))
    assert adapter.received(generation, instrument(), ts(base + 0.2))
    return generation


def successful(adapter: KrakenSpotFixture) -> int:
    generation = start(adapter)
    assert adapter.received(generation, ticker(1), ts(1.1))
    return generation


def test_spot_bbo_uses_exact_decimal_and_distinct_utc_source_and_receive():
    adapter = KrakenSpotFixture()
    generation = successful(adapter)
    expected = adapter.view(ts(1.1))
    assert expected.market_state == "open" and expected.reason == "available"
    quote = expected.quote
    assert quote is not None
    assert (quote.symbol, quote.source, quote.market_kind) == (SYMBOL, SOURCE, "spot")
    assert quote.bid == Decimal("49999.10000013") and quote.ask == Decimal("50000.00000029")
    assert quote.source_at == ts(1) and quote.received_at == ts(1.1)
    assert not hasattr(quote, "mark_price")
    assert adapter.received(generation, ticker(1.2, "update", bid="49998"), ts(1.3))
    assert adapter.view(ts(1.3)).quote.bid == Decimal(49998)


def test_disconnect_invalidates_and_old_tokens_or_older_snapshots_cannot_recover():
    adapter = KrakenSpotFixture()
    first = successful(adapter)
    adapter.disconnected(first)
    assert adapter.view(ts(1.1)).quote is None
    assert not adapter.received(first, ticker(1.2), ts(1.25))

    second = adapter.connected(ts(1.3))
    assert not adapter.received(second, ticker(1.35), ts(1.4))
    assert not adapter.received(first, system(), ts(1.45))
    assert adapter.received(second, system(connection_id=102), ts(1.5))
    assert adapter.received(second, instrument(), ts(1.55))
    assert not adapter.received(second, ticker(1), ts(1.6))   # timestamp from prior accepted quote
    assert not adapter.received(second, ticker(1.65, "update"), ts(1.7))
    assert adapter.view(ts(1.7)).quote is None
    assert adapter.received(second, ticker(1.75), ts(1.8))
    adapter.disconnected(first)  # stale socket close cannot erase new price
    assert adapter.view(ts(1.8)).quote.source_at == ts(1.75)


def test_requires_target_instrument_snapshot_and_known_system_status():
    adapter = KrakenSpotFixture()
    generation = adapter.connected(ts(0))
    assert adapter.received(generation, _HEARTBEAT, ts(0.1))
    assert not adapter.received(generation, ticker(0.2), ts(0.25))
    assert adapter.received(generation, system(), ts(0.3))
    assert adapter.received(generation, instrument(kind="update"), ts(0.4))
    assert not adapter.received(generation, ticker(0.5), ts(0.6))
    assert adapter.received(generation, instrument(target=False), ts(0.7))
    assert not adapter.received(generation, ticker(0.8), ts(0.9))
    assert adapter.received(generation, instrument(), ts(1))
    assert not adapter.received(generation, ticker(1.1, symbol="BTC/USD"), ts(1.2))
    assert adapter.received(generation, ticker(1.3), ts(1.4))


def test_market_close_and_reopen_needs_ticker_snapshot():
    adapter = KrakenSpotFixture()
    generation = successful(adapter)
    assert adapter.received(generation, system("maintenance"), ts(1.2))
    assert adapter.view(ts(1.2)).market_state == "market_closed"
    assert adapter.view(ts(1.2)).quote is None
    assert adapter.received(generation, system(), ts(1.3))
    assert not adapter.received(generation, ticker(1.4, "update"), ts(1.45))
    assert adapter.received(generation, ticker(1.5), ts(1.6))
    assert adapter.received(generation, instrument("post_only", "update"), ts(1.7))
    assert adapter.view(ts(1.7)).market_state == "market_closed"
    assert adapter.view(ts(1.7)).quote is None
    assert adapter.received(generation, instrument(kind="update"), ts(1.8))
    assert not adapter.received(generation, ticker(1.9, "update"), ts(1.95))
    assert adapter.received(generation, ticker(2), ts(2.1))


def test_heartbeat_maintains_link_but_does_not_extend_price_lifetime():
    adapter = KrakenSpotFixture(link_age=timedelta(seconds=4))
    generation = successful(adapter)
    for at in (3, 6, 9):
        assert adapter.received(generation, _HEARTBEAT, ts(at))
    assert adapter.view(ts(11)).quote is not None  # exact limit
    assert adapter.received(generation, _HEARTBEAT, ts(12))
    assert adapter.view(ts(12)).quote is None
    assert adapter.view(ts(12)).reason == "stale_quote"
    assert not adapter.received(generation, ticker(12.1, "update"), ts(12.2))
    assert adapter.received(generation, ticker(12.3), ts(12.4))
    assert adapter.view(ts(12.4)).quote is not None


def test_link_silence_retires_generation_even_while_old_price_is_young():
    adapter = KrakenSpotFixture()
    generation = successful(adapter)
    assert adapter.view(ts(5.11)).reason == "heartbeat_timeout"
    assert adapter.view(ts(5.11)).quote is None
    assert not adapter.received(generation, _HEARTBEAT, ts(5.2))
    assert not adapter.received(generation, ticker(5.3), ts(5.4))


def test_rejects_equal_older_future_expired_and_receive_time_regressions():
    adapter = KrakenSpotFixture()
    generation = successful(adapter)
    assert not adapter.received(generation, ticker(1, "update"), ts(1.2))
    assert not adapter.received(generation, ticker(0.9, "update"), ts(1.3))
    assert not adapter.received(generation, ticker(1.5, "update"), ts(1.4))
    assert not adapter.received(generation, ticker(1.4, "update"), ts(1.3))
    assert not adapter.received(generation, ticker(-12), ts(1.5))
    assert adapter.view(ts(1.5)).quote.source_at == ts(1)
    assert adapter.view(ts(1.3)).reason == "clock_regressed"


@pytest.mark.parametrize("bad", [
    ticker(1.2, bid="50001", ask="50000"),
    ticker(1.2, bid="50000", ask="50000"),
    ticker(1.2, bid="-1"),
    ticker(1.2, ask="NaN"),
    ticker(1.2, bid='"49999.0"'),
    ticker(1.2).replace(timestamp(1.2), "2026-01-08 00:00:01"),
    ticker(1.2).replace('"bid":', '"bid":2,"bid":'),
    "{not-json",
])
def test_malformed_fields_do_not_leave_a_publishable_quote(bad):
    adapter = KrakenSpotFixture()
    generation = successful(adapter)
    assert not adapter.received(generation, bad, ts(1.3))
    assert adapter.view(ts(1.3)).quote is None
    assert not adapter.received(generation, ticker(1.4), ts(1.5))
    assert adapter.received(generation, system(), ts(1.6))
    assert adapter.received(generation, instrument(), ts(1.7))
    assert adapter.received(generation, ticker(1.8), ts(1.9))


def test_explicitly_request_bbo_and_do_not_treat_ack_as_market_health():
    instrument_request, ticker_request = spot_subscription_messages()
    assert instrument_request["params"] == {"channel": "instrument", "snapshot": True}
    assert ticker_request["params"] == {
        "channel": "ticker", "symbol": [SYMBOL], "event_trigger": "bbo", "snapshot": True,
    }
    adapter = KrakenSpotFixture()
    generation = adapter.connected(ts(0))
    assert not adapter.received(generation, '{"method":"subscribe","success":true}', ts(0.1))
    assert adapter.view(ts(0.1)).market_state == "unknown"
    assert not adapter.received(generation, ticker(0.12), ts(0.14))


def test_changed_provider_connection_identifier_retires_the_old_wire_generation():
    adapter = KrakenSpotFixture()
    generation = successful(adapter)
    assert not adapter.received(generation, system(connection_id=202), ts(1.2))
    assert adapter.view(ts(1.2)).reason == "connection_changed"
    assert not adapter.received(generation, ticker(1.3), ts(1.4))
