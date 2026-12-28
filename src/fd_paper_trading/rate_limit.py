"""Per-owner request budgets, independent of market data and execution."""
import time
import uuid
from collections import OrderedDict


class _TokenBucket:
    __slots__ = ("rate", "burst", "tokens", "ts")

    def __init__(self, rate: float, burst: float) -> None:
        self.rate = rate
        self.burst = burst
        self.tokens = float(burst)
        self.ts = time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.ts) * self.rate)
        self.ts = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class RateLimiter:
    """Per-account token buckets, LRU-bounded.

    Local to one event loop. The practice venue elects exactly one serving API.
    """

    def __init__(self, rate: float, burst: float, max_accounts: int = 10_000) -> None:
        self.rate = rate
        self.burst = burst
        self.max_accounts = max_accounts
        self._buckets: OrderedDict[uuid.UUID, _TokenBucket] = OrderedDict()

    def allow(self, account_id: uuid.UUID) -> bool:
        bucket = self._buckets.get(account_id)
        if bucket is None:
            if len(self._buckets) >= self.max_accounts:
                self._buckets.popitem(last=False)
            bucket = _TokenBucket(self.rate, self.burst)
            self._buckets[account_id] = bucket
        self._buckets.move_to_end(account_id)
        return bucket.allow()
