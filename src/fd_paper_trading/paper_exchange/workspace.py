"""Admission limits for one elected practice venue."""
from contextlib import contextmanager
from uuid import UUID

from anyio import CapacityLimiter, WouldBlock

from ..errors import APIError
from ..rate_limit import RateLimiter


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
        # Bound active placements without expanding the DB pool. AnyIO hands
        # a released token to a waiting task before a new replay can take it.
        self.placements = CapacityLimiter(min(24, pool_size) if pool_size > 0 else 24)
        self.exports = Slots(per_owner=1, total=4)
        self.export_rate = RateLimiter(rate=1, burst=8)
        self.compute = Slots(per_owner=2, total=8)
        self.streams = Slots(per_owner=6, total=1024)

    def usage(self, owner: UUID) -> dict:
        return {name: slots.usage(owner) for name, slots in (
            ("exports", self.exports), ("compute", self.compute), ("streams", self.streams)
        )}
