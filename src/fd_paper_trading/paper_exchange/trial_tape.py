"""Read-only trial quotes. Only paper execution may simulate liquidity."""

from decimal import InvalidOperation

from ..errors import APIError
from .catalogue import PAIRS
from .day_window import EMPTY, reference_stats
from .market import _book
from .public_data import CRYPTO, positive
from .recording import RecordedTape, executable, unpack
from .sessions import public_session
from .tape import TRIAL_QUOTES
from .trial_quotes import TrialPublicData


class TrialTape(RecordedTape):
    name = TRIAL_QUOTES
    trust_env = False
    align_unfinished_candle = False
    max_age = {"binance_spot": 5, "hyperliquid_xyz": 5, "gtrade_fx": 10}

    def __init__(self, *, data: TrialPublicData):
        # Require the restricted reader supplied by the trial application.
        super().__init__(data=data)
        self._mismatched = {}

    async def restore(self, app):
        await super().restore(app)
        # Do not let an instrument remap after restart silently transfer open
        # orders to another contract. Keep its last real mark for cancellation
        # and private valuation only, without interrupting the other feeds.
        self._mismatched = {s: self.latest.pop(s) for s in tuple(self.latest)
                            if not self._accepts(s, self.latest[s][1])}
        self.data.anomalies.update(self._mismatched)

    def frame(self, symbol, now):
        if symbol in self._mismatched:
            at, row = self._mismatched[symbol]
            if row.get("source") in self.max_age:
                return unpack(symbol, at, row, False)
        return super().frame(symbol, now)

    def source_for(self, symbol):
        if symbol not in CRYPTO and not self.data.reference_provider.tickers.get(symbol):
            return "unavailable"
        source = self.data.source_for(symbol)
        return source if source in self.max_age else "unavailable"

    def _accepts(self, symbol, data):
        source = self.source_for(symbol)
        reference = None if symbol in CRYPTO else self.data.reference_provider.tickers.get(symbol)
        return (source != "unavailable" and data.get("source") == source and data.get("reference") == reference
                and (data.get("simulated_depth") is True) == (source == "gtrade_fx"))

    def _connected(self, symbol, data):
        connection = self.data.connection_for(symbol)
        return connection is not None and data.get("connection") == connection

    def _eligible(self, symbol, data, now):
        # Re-delivery of an old price cannot restart the freshness clock.
        return (symbol not in self._mismatched and self._accepts(symbol, data)
                and all(type(ts) is int and 0 <= now - ts <= self.max_age[data["source"]]
                        for ts in (data.get("observed_at"), data.get("received_at")))
                and executable(symbol, data, now))

    def _observations(self, now):
        for symbol, row in self.data.observations(now):
            if symbol in self._mismatched or not self._accepts(symbol, row):
                if symbol in PAIRS:
                    self.data.anomalies.add(symbol)
                continue
            if not self._connected(symbol, row):
                continue
            if (not all(type(ts) is int and 0 < ts <= now for ts in (row.get("observed_at"), row.get("received_at")))
                    or type(row.get("serial")) is not int or row["serial"] <= 0):
                self.data.anomalies.add(symbol)
                continue
            try:
                if row["source"] == "gtrade_fx":
                    # Only a price-only instrument can opt into paper liquidity.
                    # Missing or damaged public depth must never trigger this branch.
                    pair = PAIRS[symbol]
                    price = positive(row["price"]).quantize(pair.price_step)
                    if price <= 0:
                        raise ValueError("Price below execution precision")
                    book = _book(pair, row["observed_at"], price)
                    positive(book["bids"][-1]["price"])
                    row = dict(row, book=book)
                if not unpack(symbol, now, row, True).usable(now):
                    raise ValueError("No usable paper execution price")
            except (ValueError, TypeError, KeyError, IndexError, InvalidOperation):
                self.data.anomalies.add(symbol)
                continue
            yield symbol, row

    def book_kind(self, symbol):
        return "simulated" if self.source_for(symbol) == "gtrade_fx" else "public"

    def _summary(self, pair, now):
        row = super()._summary(pair, now)
        if row["observed_at"]:
            row["age_seconds"] = max(row["age_seconds"], now - row["observed_at"])
        if not row["observed_at"]:
            row.update(EMPTY)
        if pair.symbol not in CRYPTO:
            if self.source_for(pair.symbol) == "unavailable":
                row.update(source="unavailable", quality="unavailable", reference=None)
            elif pair.symbol not in self._mismatched and row["observed_at"]:
                row.update(reference_stats(getattr(self.data, "windows", {}).get(pair.symbol), now))
        row["book_kind"] = self.book_kind(pair.symbol)
        return row

    async def snapshot(self, now, pair, timeframe, limit):
        if pair and pair.symbol == "XGUSD":
            raise APIError("unknown_symbol", "Unknown trial instrument", 404)
        unavailable = pair and (pair.symbol in self._mismatched or self.source_for(pair.symbol) == "unavailable")
        result = await super().snapshot(now, None if unavailable else pair, timeframe, limit)
        result["markets"] = [m for m in result["markets"] if m["symbol"] != "XGUSD"]
        if pair:
            if unavailable:
                result["detail"] = dict(symbol=pair.symbol, timeframe=timeframe, candles=[],
                                        book={"asks": [], "bids": []}, trades=[])
            detail = result["detail"]
            detail["source"] = self.source_for(pair.symbol)
            detail["book_kind"] = self.book_kind(pair.symbol)
            if detail["book_kind"] == "simulated":
                detail["trades"] = []
        return result

    def feed_health(self, now):
        """Keep a healthy 24/7 source from masking an outage in another open market."""
        feeds = {}
        for symbol in PAIRS:
            source = self.source_for(symbol)
            if source == "unavailable":
                continue
            counts = feeds.setdefault(source, dict(expected=0, fresh=0, closed=0, stale=0))
            if not public_session(symbol, now)["open"]:
                counts["closed"] += 1
                continue
            counts["expected"] += 1
            ready = symbol in self.latest and self.frame(symbol, now).usable(now)
            counts["fresh" if ready else "stale"] += 1
        return feeds
