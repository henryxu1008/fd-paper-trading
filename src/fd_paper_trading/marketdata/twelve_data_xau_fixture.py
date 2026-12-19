"""Offline read-only fixture for Twelve Data's XAU/USD WebSocket quote shape.

Shape source: https://twelvedata.com/docs/websocket/websocket-getting-started
The provider's price example is reference data, not an executable quote:
https://support.twelvedata.com/en/articles/11850499-understanding-price-deviations-in-commodities-and-forex-data

Only explicitly wrapped, hand-written fixture input belongs here. Neither
network access nor fixture authenticity can be inferred from JSON shape.
Output is always labeled synthetic and is intentionally not a MarketDataProvider,
execution Quote, or simulation mark. No market calendar is inferred.
"""

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

Delivery = Literal["realtime", "delayed"]  # fixture timing, never a live-data claim
Freshness = Literal["fresh", "stale", "unavailable"]
_MAX_QUOTE_AGE_S = 30  # fixture UX policy, not a feed SLA
_MAX_UTC_S = 4_102_444_799  # bound a UNIX-seconds wire value; reject milliseconds
_IDENTITY = {
    "event": "price",
    "symbol": "XAU/USD",
    "currency": "USD",
    "currency_base": "Gold Spot",
    "currency_quote": "US Dollar",
    "type": "Physical Currency",
}
_PRICE_FIELDS = frozenset((*_IDENTITY, "timestamp", "price"))
_PRICE_AND_SPREAD_FIELDS = _PRICE_FIELDS | {"bid", "ask"}


@dataclass(frozen=True, slots=True, kw_only=True)
class SyntheticGoldFrame:
    payload: str
    received_at_utc: int
    simulated_delivery: Delivery = "realtime"
    declared_delay_seconds: int = 0


@dataclass(frozen=True, slots=True)
class GoldIndicativeFixtureQuote:
    price: Decimal
    source_at_utc: int
    received_at_utc: int
    simulated_delivery: Delivery
    declared_delay_seconds: int
    source: Literal["twelve_data_ws_fixture"] = field(init=False, default="twelve_data_ws_fixture")
    source_symbol: Literal["XAU/USD"] = field(init=False, default="XAU/USD")
    quote_currency: Literal["USD"] = field(init=False, default="USD")
    base_unit: Literal["troy_ounce"] = field(init=False, default="troy_ounce")
    kind: Literal["indicative"] = field(init=False, default="indicative")
    provenance: Literal["synthetic"] = field(init=False, default="synthetic")

    @property
    def simulated_publication_utc(self) -> int:
        return self.source_at_utc + self.declared_delay_seconds


@dataclass(frozen=True, slots=True)
class GoldFixtureView:
    quote: GoldIndicativeFixtureQuote | None
    freshness: Freshness
    reason: str | None = None
    market_session: Literal["unknown"] = field(init=False, default="unknown")
    executable: Literal[False] = field(init=False, default=False)


def _epoch_seconds(value: object) -> int:
    if type(value) is not int or not 0 < value <= _MAX_UTC_S:
        raise ValueError("expected bounded UNIX timestamp in UTC seconds")
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON fields")
    return result


def _invalid_constant(_: str) -> None:
    raise ValueError("non-finite market data")


def _positive_price(value: object) -> Decimal:
    if type(value) is int:
        value = Decimal(value)
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or value <= 0
        or value.adjusted() >= 9
        or value.as_tuple().exponent < -12
    ):
        raise ValueError("expected positive bounded numeric JSON price")
    return value


def _as_fixture_quote(frame: SyntheticGoldFrame) -> GoldIndicativeFixtureQuote:
    received = _epoch_seconds(frame.received_at_utc)
    delivery, delay = frame.simulated_delivery, frame.declared_delay_seconds
    if type(delay) is not int or not (
        delivery == "realtime" and delay == 0 or delivery == "delayed" and 0 < delay <= 86_400
    ):
        raise ValueError("invalid fixture delivery and delay")
    if type(frame.payload) is not str or len(frame.payload) > 4_096:
        raise ValueError("expected bounded text fixture frame")
    try:
        data = json.loads(
            frame.payload, parse_float=Decimal, parse_constant=_invalid_constant,
            object_pairs_hook=_unique_object,
        )
    except (ValueError, RecursionError, InvalidOperation) as err:
        raise ValueError("invalid fixture JSON") from err
    if not isinstance(data, dict) or data.keys() not in (_PRICE_FIELDS, _PRICE_AND_SPREAD_FIELDS):
        raise ValueError("not the documented XAU/USD price frame")
    if any(data[field] != expected for field, expected in _IDENTITY.items()):
        raise ValueError("wrong price event identity or unit")
    source = _epoch_seconds(data["timestamp"])
    if source + delay > received:
        raise ValueError("fixture publication cannot be later than receipt")
    price = _positive_price(data["price"])
    if "bid" in data and _positive_price(data["bid"]) > _positive_price(data["ask"]):
        raise ValueError("crossed fixture bid and ask")
    # The optional spread is never forwarded, not even from valid example frames.
    return GoldIndicativeFixtureQuote(price, source, received, delivery, delay)


class TwelveDataXauFixture:
    """Holding area for one display quote using an injected fixture clock."""

    def __init__(self) -> None:
        self._latest: GoldIndicativeFixtureQuote | None = None
        self._disconnected = False
        self._session_publication_floor: int | None = None
        self._awaiting_new_price = False
        self._last_view_at: int | None = None

    def disconnect(self) -> None:
        self._disconnected = True

    def reconnect(self, *, at_utc: int) -> None:
        at = _epoch_seconds(at_utc)
        if not self._disconnected:
            raise ValueError("fixture must be disconnected first")
        if (
            (self._latest is not None and at < self._latest.received_at_utc)
            or (self._last_view_at is not None and at < self._last_view_at)
            or (self._session_publication_floor is not None and at < self._session_publication_floor)
        ):
            raise ValueError("reconnection clock cannot move backwards")
        self._disconnected = False
        self._session_publication_floor = at
        self._awaiting_new_price = True

    def accept_synthetic(self, frame: SyntheticGoldFrame) -> bool:
        """Return False for replay, out-of-order receipt or a buffered old frame."""
        if type(frame) is not SyntheticGoldFrame:
            raise TypeError("explicit SyntheticGoldFrame required")
        if self._disconnected:
            raise ValueError("fixture is disconnected")
        quote = _as_fixture_quote(frame)
        published_at = quote.simulated_publication_utc
        # Keep this floor for every frame in the resumed session, even
        # after a valid first quote clears the display's wait state.
        if self._session_publication_floor is not None and published_at < self._session_publication_floor:
            return False
        previous = self._latest
        # Source timestamps only identify whole seconds. For an ambiguous
        # same-second update, prefer retaining the accepted value to guessing.
        if previous is not None and (
            quote.source_at_utc <= previous.source_at_utc
            or quote.received_at_utc < previous.received_at_utc
            or published_at < previous.simulated_publication_utc
        ):
            return False
        self._latest = quote
        self._awaiting_new_price = False
        return True

    def view(self, *, now_utc: int) -> GoldFixtureView:
        now = _epoch_seconds(now_utc)
        quote = self._latest
        if (
            (self._last_view_at is not None and now < self._last_view_at)
            or (quote is not None and now < quote.received_at_utc)
            or (self._session_publication_floor is not None and now < self._session_publication_floor)
        ):
            return GoldFixtureView(None, "unavailable", "clock_before_observation")
        self._last_view_at = now
        if self._disconnected:
            return GoldFixtureView(quote, "stale" if quote else "unavailable", "disconnected")
        if self._awaiting_new_price:
            return GoldFixtureView(quote, "stale" if quote else "unavailable", "awaiting_new_price")
        if quote is None:
            return GoldFixtureView(None, "unavailable", "no_price")
        if (
            now - quote.received_at_utc > _MAX_QUOTE_AGE_S
            or now - quote.simulated_publication_utc > _MAX_QUOTE_AGE_S
        ):
            return GoldFixtureView(quote, "stale", "expired")
        return GoldFixtureView(quote, "fresh")
