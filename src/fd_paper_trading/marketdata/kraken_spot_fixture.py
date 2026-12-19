"""Pure frame/state adapter for Kraken Spot v2 BTC/USDT BBO.

No transport, runtime registration, or execution integration. A caller must
use the subscription described here and tag callbacks with their generation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

SYMBOL = "BTC/USDT"
SOURCE = "kraken_spot_ws_v2"
_MAX_FRAME_BYTES = 4 * 1024 * 1024
_RFC3339 = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})")
_SYSTEM_STATES = {"online", "cancel_only", "maintenance", "post_only"}
_PAIR_STATES = {
    "cancel_only", "delisted", "limit_only", "maintenance", "online",
    "post_only", "reduce_only", "work_in_progress",
}


def spot_subscription_messages() -> tuple[dict, dict]:
    """Documented payloads, returned as data only (nothing is sent)."""
    return (
        {"method": "subscribe", "params": {"channel": "instrument", "snapshot": True}},
        {"method": "subscribe", "params": {
            "channel": "ticker", "symbol": [SYMBOL], "event_trigger": "bbo", "snapshot": True,
        }},
    )


@dataclass(frozen=True, slots=True)
class SpotBbo:
    symbol: str
    source: str
    market_kind: Literal["spot"]
    bid: Decimal
    ask: Decimal
    source_at: datetime
    received_at: datetime


@dataclass(frozen=True, slots=True)
class FeedView:
    market_state: Literal["open", "market_closed", "unknown"]
    reason: str
    quote: SpotBbo | None


def _no_constant(value: str) -> None:
    raise ValueError(f"Non-JSON numeric constant: {value}")


def _unique_fields(entries: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in entries:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _decode(raw: str | bytes) -> dict:
    if not isinstance(raw, (str, bytes)) or len(raw) > _MAX_FRAME_BYTES:
        raise ValueError("Invalid frame")
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
        if len(raw) > _MAX_FRAME_BYTES:
            raise ValueError("Invalid frame")
    data = json.loads(raw, parse_float=Decimal, parse_constant=_no_constant, object_pairs_hook=_unique_fields)
    if not isinstance(data, dict):
        raise ValueError("Expected object frame")
    return data


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("A timezone-aware clock is required")
    return value.astimezone(UTC)


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or _RFC3339.fullmatch(value) is None or value.endswith("-00:00"):
        raise ValueError("Expected a known-offset RFC3339 source timestamp")
    # Python datetime has microsecond resolution. Distinct events which
    # collide at that resolution are conservatively treated as unordered.
    return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _positive_decimal(value: object) -> Decimal:
    if type(value) is not int and not isinstance(value, Decimal):
        raise ValueError("Expected a JSON number")
    parsed = Decimal(value)
    if not parsed.is_finite() or parsed <= 0 or not -24 <= parsed.adjusted() <= 20:
        raise ValueError("Expected a positive bounded Decimal")
    return parsed


def _object_rows(frame: dict) -> list[dict]:
    data = frame.get("data")
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ValueError("Expected object rows")
    return data


class KrakenSpotFixture:
    """Deterministic single-consumer state machine. All clocks are supplied by the caller."""

    def __init__(
        self,
        *,
        quote_age: timedelta = timedelta(seconds=10),
        link_age: timedelta = timedelta(seconds=4),
    ) -> None:
        if quote_age <= timedelta(0) or link_age <= timedelta(0):
            raise ValueError("Age limits must be positive")
        self._quote_age = quote_age
        self._link_age = link_age
        self._serial = 0
        self._generation: int | None = None
        self._receive_watermark: datetime | None = None
        self._link_seen: datetime | None = None
        self._server_id: int | None = None
        self._system: str | None = None
        self._pair: str | None = None
        self._pair_snapshot = False
        self._source_watermark: datetime | None = None
        self._quote: SpotBbo | None = None
        self._reason = "disconnected"

    def connected(self, received_at: datetime) -> int:
        """Start a clean epoch. Tag frames with the returned token at their source."""
        at = _utc(received_at)
        self._serial += 1
        self._generation = self._serial
        self._receive_watermark = self._link_seen = at
        self._server_id = None
        self._reset_health("awaiting_status")
        return self._serial

    def disconnected(self, generation: int) -> None:
        if self._generation == generation:
            self._retire("disconnected")

    def _reset_health(self, reason: str) -> None:
        self._system = self._pair = None
        self._pair_snapshot = False
        self._invalidate_quote(reason)

    def _invalidate_quote(self, reason: str) -> None:
        self._quote = None
        self._reason = reason

    def _retire(self, reason: str) -> None:
        self._generation = None
        self._link_seen = None
        self._server_id = None
        self._reset_health(reason)

    def _expire(self, now: datetime) -> None:
        if self._link_seen is not None and now - self._link_seen > self._link_age:
            self._retire("heartbeat_timeout")
        elif self._quote is not None and now - self._quote.source_at > self._quote_age:
            self._invalidate_quote("stale_quote")

    def view(self, now: datetime) -> FeedView:
        at = _utc(now)
        if self._receive_watermark is not None and at < self._receive_watermark:
            return FeedView("unknown", "clock_regressed", None)
        self._expire(at)
        if self._system is not None and self._system != "online":
            return FeedView("market_closed", f"system_{self._system}", None)
        if self._pair is not None and self._pair != "online":
            return FeedView("market_closed", f"pair_{self._pair}", None)
        if self._system != "online" or not self._pair_snapshot or self._pair != "online":
            return FeedView("unknown", self._reason, None)
        return FeedView("open", self._reason, self._quote)

    def received(self, generation: int, raw: str | bytes, received_at: datetime) -> bool:
        """Consume a fixture frame; False means it was ignored or rejected."""
        if self._generation is None or generation != self._generation:
            return False
        at = _utc(received_at)
        if self._receive_watermark is not None and at < self._receive_watermark:
            return False
        self._expire(at)
        if generation != self._generation:
            return False
        self._receive_watermark = at
        try:
            frame = _decode(raw)
            channel = frame.get("channel")
            if channel == "status":
                useful = self._status(frame)
            elif channel == "instrument":
                useful = self._instrument(frame)
            elif channel == "ticker":
                useful = self._ticker(frame, at)
            elif channel == "heartbeat":
                # A bare transport signal cannot authorize a quote or extend source freshness.
                useful = frame == {"channel": "heartbeat"}
            else:
                return False  # other channel/ack frames do not count as source health
        except (ValueError, TypeError, ArithmeticError, RecursionError):
            self._reset_health("malformed_frame")
            return False
        if useful and generation == self._generation:
            self._link_seen = at
        return useful

    def _status(self, frame: dict) -> bool:
        rows = _object_rows(frame)
        if frame.get("type") != "update" or len(rows) != 1:
            raise ValueError("Invalid status envelope")
        status = rows[0]
        system = status.get("system")
        server_id = status.get("connection_id")
        if status.get("api_version") != "v2" or system not in _SYSTEM_STATES:
            raise ValueError("Invalid system status")
        if type(server_id) is not int or server_id <= 0:
            raise ValueError("Invalid connection identity")
        if self._server_id is not None and server_id != self._server_id:
            self._retire("connection_changed")
            return False
        if system != "online":
            self._invalidate_quote(f"system_{system}")
        elif self._system != "online":
            self._invalidate_quote("awaiting_snapshot" if self._pair == "online" else "awaiting_instrument")
        self._server_id = server_id
        self._system = system
        return True

    def _instrument(self, frame: dict) -> bool:
        kind = frame.get("type")
        data = frame.get("data")
        if kind not in ("snapshot", "update") or not isinstance(data, dict):
            raise ValueError("Invalid instrument envelope")
        pairs = data.get("pairs", [])
        if not isinstance(pairs, list) or not all(isinstance(pair, dict) for pair in pairs):
            raise ValueError("Invalid instrument pairs")
        matches = [pair for pair in pairs if pair.get("symbol") == SYMBOL]
        if len(matches) > 1:
            raise ValueError("Ambiguous target instrument")
        if not matches:
            if kind == "snapshot":
                self._pair_snapshot = False
                self._pair = None
                self._invalidate_quote("instrument_unavailable")
            return True
        match = matches[0]
        pair_status = match.get("status")
        if (match.get("base"), match.get("quote")) != ("BTC", "USDT") or pair_status not in _PAIR_STATES:
            raise ValueError("Invalid target instrument")
        if kind == "snapshot":
            self._pair_snapshot = True
        if pair_status != "online":
            self._invalidate_quote(f"pair_{pair_status}")
        elif self._pair != "online":
            self._invalidate_quote("awaiting_snapshot" if self._system == "online" else "awaiting_status")
        self._pair = pair_status
        return True

    def _ticker(self, frame: dict, received_at: datetime) -> bool:
        kind = frame.get("type")
        if kind not in ("snapshot", "update"):
            raise ValueError("Invalid ticker type")
        rows = _object_rows(frame)
        matches = [row for row in rows if row.get("symbol") == SYMBOL]
        if len(matches) > 1:
            raise ValueError("Ambiguous target BBO")
        if not matches:
            return False
        row = matches[0]
        at = _timestamp(row.get("timestamp"))
        if (
            at > received_at
            or received_at - at > self._quote_age
            or (self._source_watermark is not None and at <= self._source_watermark)
        ):
            return False
        bid, ask = _positive_decimal(row.get("bid")), _positive_decimal(row.get("ask"))
        for quantity in ("bid_qty", "ask_qty"):
            if quantity in row:
                _positive_decimal(row[quantity])
        if bid >= ask:
            raise ValueError("Locked or crossed BBO")
        if self._system != "online" or self._pair != "online" or not self._pair_snapshot:
            return False
        if kind != "snapshot" and self._quote is None:
            return False
        self._quote = SpotBbo(SYMBOL, SOURCE, "spot", bid, ask, at, received_at)
        self._source_watermark = at
        self._reason = "available"
        return True
