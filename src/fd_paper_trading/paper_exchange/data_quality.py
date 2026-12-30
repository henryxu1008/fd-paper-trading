"""Coverage of retained market data. Never starts or polls a data provider."""

import asyncio

from sqlalchemy import select

from ..errors import APIError
from .catalogue import PAIRS
from .models import RecordedQuote
from .public_data import CRYPTO, REFERENCES
from .recording import RETENTION_SECONDS, depth_event
from .tape import TRIAL_QUOTES, SyntheticTape, session_open
from .trial_quotes import XYZ_INTERVAL

MAX_MINUTES = RETENTION_SECONDS // 60
_YEAR_2000 = 946684800


def gaps(missing: list[int], step: int) -> list[dict]:
    """Sorted missing slots to half-open spans. Never merge across a market break."""
    spans = []
    for ts in missing:
        if spans and spans[-1]["stop"] == ts:
            spans[-1]["stop"] += step
            spans[-1]["count"] += 1
        else:
            spans.append(dict(start=ts, stop=ts + step, count=1))
    return spans


def _identity(tape, symbol):
    if tape.name == SyntheticTape.name:
        return "synthetic", tape.name, None, tape.tick
    if symbol in CRYPTO:
        return "recorded", "binance_spot", None, tape.tick
    provider = tape.data.reference_provider
    if tape.name == TRIAL_QUOTES:
        source = tape.source_for(symbol)
        if source != "unavailable":
            step = XYZ_INTERVAL if source == "hyperliquid_xyz" else tape.tick
            return "recorded", source, provider.tickers[symbol], step
        return "unavailable", source, None, tape.tick
    if symbol in REFERENCES and (ticker := provider.tickers.get(symbol)):
        return "recorded", provider.source, ticker, 60
    return "unavailable", "unavailable", None, 60


def _measure(tape, symbol, identity, slots, rows):
    mode, source, reference, step = identity
    expected = {at for at in slots if session_open(tape, PAIRS[symbol], at)} if mode != "unavailable" else set()
    observed = set()
    usable = set(expected) if mode == "synthetic" else set()
    unverified = set()
    for data in rows:
        slot = data["at"] - data["at"] % step
        if slot not in expected or (data["source"], data["reference"]) != (source, reference):
            continue
        # A burst of reference publications counts once and cannot mask a missing minute.
        observed.add(slot)
        if tape.replayable(symbol, data["at"], data):
            usable.add(slot)
            if symbol in CRYPTO and not depth_event(symbol, data):
                unverified.add(slot)
    missing = [] if mode == "synthetic" else sorted(expected - observed)
    return dict(symbol=symbol, source=source, reference=reference, mode=mode,
                start=slots.start, stop=slots.stop, step=step,
                expected=len(expected), closed=len(slots) - len(expected) if mode != "unavailable" else 0,
                observed=len(observed), usable=len(usable), unverified_depth=len(unverified),
                missing=len(missing), gaps=gaps(missing, step))


async def recording_quality(sessions, tape, symbol: str, minutes: int, now: int, until: int | None) -> dict:
    end = now if until is None else until
    if symbol not in PAIRS or not 1 <= minutes <= MAX_MINUTES or not _YEAR_2000 <= end <= now:
        raise APIError("invalid_range", "Choose a known symbol and a completed recording window")
    identity = _identity(tape, symbol)
    mode, _, _, step = identity
    stop = end - end % step
    slots = range(stop - minutes * 60, stop, step)
    rows = []
    if mode == "recorded":
        # Project only eligibility metadata. The (symbol, at) primary key bounds the scan
        # even when outstanding orders require retaining much older books.
        q = RecordedQuote
        fields = ("source", "reference", "executable", "received_at", "observed_at", "depth_event_ms", "simulated_depth")
        async with sessions() as session:
            rows = (await session.execute(select(q.at, *(q.data[k].label(k) for k in fields)).where(
                q.symbol == symbol, q.at >= slots.start, q.at < slots.stop,
            ))).mappings().all()
    return await asyncio.to_thread(_measure, tape, symbol, identity, slots, rows)
