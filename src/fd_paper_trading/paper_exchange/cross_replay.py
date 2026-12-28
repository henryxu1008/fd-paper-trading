"""Account-wide first crossing between consecutive order events.

The position queue already orders individual fills, stops and funding events.
Between those events cash, size, and collateral are constant. Only prices move.
"""

from collections import defaultdict, deque
from decimal import Decimal

import numpy as np

from . import market
from .catalogue import DAY, PAIRS, TICK
from .risk import Pool, cross_lots
from .rules import CASH_STEP, ZERO, number
from .tape import SYNTHETIC, Frame


def _prices(lots, ts):
    return {symbol: market.price_at(PAIRS[symbol], ts) for symbol in {t.symbol for t in lots}}


def _first_breach(balance, lots, after, until):
    """Use the existing daily tick arrays to skip clearly solvent samples.

    Floats only select candidates. Check each candidate (including all near the
    numerical boundary) with the same Decimal arithmetic used for live risk.
    """
    if after >= until:
        return None
    if until - after <= TICK * 3:
        for ts in range(after + TICK, until + 1, TICK):
            if Pool(balance, lots, _prices(lots, ts)).buffer <= 0:
                return ts
        return None

    sensitivity = defaultdict(Decimal)
    fixed = balance
    for t in lots:
        size = t.quantity / PAIRS[t.symbol].quote_per_usdt
        side = 1 if t.side == "LONG" else -1
        fixed += t.collateral - Decimal(t.plan.get("cross_offset", "0")) - side * t.entry_price * size
        sensitivity[t.symbol] += (side - Decimal(t.plan["maintenance_rate"])) * size
    for start in range(after + TICK, until + 1, DAY):
        end = min(until, start + DAY - TICK)
        delta = np.full((end - start) // TICK + 1, float(fixed))
        magnitude = abs(float(fixed))
        for symbol, slope in sensitivity.items():
            pair = PAIRS[symbol]
            # Carry the Friday mark during the weekend, just like the live tape.
            for day in range(start // DAY, end // DAY + 1):
                origin = day * DAY
                lo, hi = max(start, origin), min(end, origin + DAY - TICK)
                if pair.is_open(origin):
                    prices = market._day(pair, day)[0][(lo - origin) // TICK:(hi - origin) // TICK + 1]
                    component = float(slope * pair.price_step) * prices
                    magnitude += float(np.max(np.abs(component)))
                else:
                    component = float(slope * market.price_at(pair, lo))
                    magnitude += abs(component)
                delta[(lo - start) // TICK:(hi - start) // TICK + 1] += component
        tolerance = float(CASH_STEP) * len(lots) + magnitude * 1e-12
        for index in np.flatnonzero(delta <= tolerance):
            ts = start + int(index) * TICK
            if Pool(balance, lots, _prices(lots, ts)).buffer <= 0:
                return ts
    return None


class CrossReplay:
    def __init__(self, tape, trades):
        self.synthetic = tape is SYNTHETIC
        lots = cross_lots(trades)
        self.at = max((t.checked_at for t in lots), default=min(t.checked_at for t in trades))
        self.marks = {t.symbol: Decimal(t.plan["risk_mark"]) for t in lots}
        self.frames = {}
        self.samples = deque()

    def load(self, windows):
        """Keep the pool's last observed marks and depth across page boundaries."""
        groups = defaultdict(dict)
        for symbol, history in windows.items():
            for frame in history:
                if frame.at > self.at:
                    groups[frame.at][symbol] = frame
        self.samples.extend(sorted(groups.items()))

    def observe(self, frame: Frame):
        symbol = frame.quote.instrument_id
        self.marks[symbol] = frame.mark
        self.frames[symbol] = frame

    def spendable(self, balance, trades, ts):
        lots = cross_lots(trades)
        if not lots:
            return balance
        if any(t.plan.get("exit") == "LIQUIDATED" for t in lots):
            return ZERO
        if not self.synthetic and any(t.symbol not in self.frames or self.frames[t.symbol].at != ts
                                      or not self.frames[t.symbol].usable(ts) for t in lots):
            # Never spend additional collateral on a gap using an unconfirmed
            # cross mark from a different publication.
            return ZERO
        return Pool(balance, lots, self.marks).free

    def advance(self, balance, trades, until):
        """Return the first insolvency and only that tick's executable frames."""
        if until < self.at:
            return None
        lots = cross_lots(trades)
        checking = lots and not all(t.plan.get("exit") == "LIQUIDATED" for t in lots)
        # An immediately preceding fill or funding debit may itself breach.
        if checking and Pool(balance, lots, self.marks).buffer <= 0:
            return self.at, self._executable(lots)
        if self.synthetic:
            hit = _first_breach(balance, lots, self.at, until) if checking else None
            self.at = hit or until
            self.marks = _prices(lots, self.at)
            if hit is not None:
                return self.at, self._executable(lots)
        else:
            while self.samples and self.samples[0][0] <= until:
                self.at, frames = self.samples.popleft()
                for frame in frames.values():
                    self.observe(frame)
                if checking and Pool(balance, lots, self.marks).buffer <= 0:
                    return self.at, frames
            self.at = until
        return None

    def _executable(self, lots):
        if self.synthetic:
            return {s: SYNTHETIC.frame(s, self.at) for s in {t.symbol for t in lots}}
        return {s: f for s, f in self.frames.items() if f.at == self.at}

    def remember(self, trades):
        """Persist only the last executable mark needed after a restart."""
        for t in cross_lots(trades):
            mark = number(self.marks[t.symbol])
            if t.plan.get("risk_mark") != mark:
                t.plan = {**t.plan, "risk_mark": mark}
