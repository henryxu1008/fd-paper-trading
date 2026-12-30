"""Admission limits for one elected practice venue."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, nullcontext
from itertools import cycle
from uuid import UUID

from anyio import CapacityLimiter, WouldBlock

from ..errors import APIError
from ..rate_limit import RateLimiter


# Two independent serial batches (retry, status) can each hold one
# connection. Keep the remaining headroom for feed and scheduler work.
_BACKGROUND = 4
_RESERVE = _BACKGROUND + 2


class Slots:
    """Non-queuing grants on the elected event loop. Never retain idle owners."""

    def __init__(self, per_owner: int, total: int):
        self.per_owner = per_owner
        self._total = CapacityLimiter(total)
        self._active: dict[UUID, int] = {}

    def usage(self, owner: UUID) -> dict:
        return {"used": self._active.get(owner, 0), "limit": self.per_owner}

    @contextmanager
    def claim(self, owner: UUID):
        used = self._active.get(owner, 0)
        if used >= self.per_owner:
            raise APIError("rate_limited", "Account concurrency limit reached", 429)
        # One owner can have several independent streams on the same event loop.
        ticket = object()
        try:
            self._total.acquire_on_behalf_of_nowait(ticket)
        except WouldBlock:
            raise APIError("rate_limited", "Resource busy. Please retry later", 429) from None
        self._active[owner] = used + 1
        try:
            yield
        finally:
            self._total.release_on_behalf_of(ticket)
            self._active[owner] -= 1
            if not self._active[owner]:
                del self._active[owner]


class WorkspaceLimits:
    """Separate pools keep long downloads and calculations off the order path."""

    def __init__(self, *, pool_size=0):
        # FIFO for primary trading requests sharing the same connection pool.
        # One batch may yield to already queued placements without turning
        # every retry back into an individual writer.
        self.queued_placements = 0
        # On a replicated writer retries progress in parallel. Limit how
        # much of the FIFO any one class can occupy in front of the others.
        # These windows include holders and do not reserve idle connections.
        self._windows = None
        # Fewer active transactions shorten the ready queue at each
        # network round trip and leave room for feeds and background jobs.
        self._pool_size = pool_size
        self.placements = CapacityLimiter(min(18, pool_size) if pool_size > 0 else 18)
        # Smooth public fan-out after a shared reconnect. Every socket gets
        # an immediate frame, then reaches its own one-second cadence within
        # the first second. Private streams retain batched grant checks.
        self.public_intervals = cycle(i / 20 for i in range(20, 1, -1))
        self.exports = Slots(per_owner=1, total=4)
        self.export_rate = RateLimiter(rate=1, burst=8)
        self.compute = Slots(per_owner=2, total=8)
        self.streams = Slots(per_owner=6, total=1024)

    @contextmanager
    def with_readers(self):
        """Return feed capacity to the writer only while readers serve it."""
        # Keep the same AnyIO queue, including holders and existing waiters.
        # Preserve six pool slots for the scheduler, retries and status reads.
        prior = self.placements.total_tokens
        expanded = min(24, self._pool_size - _RESERVE)
        if prior != 18 or expanded <= prior:
            yield
            return
        self.placements.total_tokens = expanded
        self._windows = {
            "order": CapacityLimiter(6 * expanded),
            "cancel": CapacityLimiter(expanded),
            "portfolio": CapacityLimiter(expanded),
        }
        try:
            yield
        finally:
            self._windows = None
            self.placements.total_tokens = prior

    def receipt_lookup(self, pool):
        """Let the one serial, nonblocking status batch use spare pool capacity."""
        size = min(pool.size(), self._pool_size)
        if size >= self.placements.total_tokens + _RESERVE and size - pool.checkedout() > _BACKGROUND:
            return nullcontext()
        return self.trading()

    @asynccontextmanager
    async def trading(self, *, operation=None, phase=None):
        # No session, quote or quota is retained while waiting. Only time
        # acquisition, and keep cleanup outside the deadline.
        async with AsyncExitStack() as cleanup:
            with phase or nullcontext():
                placement = operation == "order"
                self.queued_placements += placement
                try:
                    async with asyncio.timeout(30):
                        if self._windows and operation in self._windows:
                            window = self._windows[operation]
                            # The shared limiter below remains a cancellation
                            # point. Do not make every admission queue twice
                            # on the event loop when its window is open.
                            try:
                                window.acquire_nowait()
                            except WouldBlock:
                                await window.acquire()
                            cleanup.callback(window.release)
                        await cleanup.enter_async_context(self.placements)
                except TimeoutError:
                    raise APIError("busy", "Trading capacity temporarily exhausted", 503) from None
                finally:
                    self.queued_placements -= placement
            yield

    def usage(self, owner: UUID) -> dict:
        return {name: slots.usage(owner) for name, slots in (
            ("exports", self.exports), ("compute", self.compute), ("streams", self.streams)
        )}
