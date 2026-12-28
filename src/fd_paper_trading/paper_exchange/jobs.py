"""Admission control shared by the archive, laboratory and strategy jobs."""

import asyncio
from contextlib import nullcontext
from uuid import UUID

from ..errors import APIError
from ..rate_limit import RateLimiter


class BoundedJobs:
    """Per-instance admission control, independent of order and wallet limits."""

    def __init__(self, name, telemetry=None, *, capacity: int = 2, rate=0.5, burst=4, pool=None):
        self.pool = pool
        self.telemetry = telemetry
        self.name = name
        self.capacity = capacity
        self.limiter = RateLimiter(rate=rate, burst=burst)
        self.pending: dict[UUID, asyncio.Task] = {}

    async def submit(self, owner: UUID, job, *args):
        if owner in self.pending or len(self.pending) >= self.capacity or not self.limiter.allow(owner):
            raise APIError("rate_limited", "Please wait before running another job", 429)

        async def compute():
            meter = self.telemetry
            # A disconnected caller must not return capacity while CPU work runs.
            with (self.pool.claim(owner) if self.pool else nullcontext()):
                with (meter.operation("compute." + self.name) if meter else nullcontext()):
                    return await job(*args)

        task = asyncio.create_task(compute(), name="compute." + self.name)
        self.pending[owner] = task

        def release(done: asyncio.Task):
            self.pending.pop(owner)
            if not done.cancelled():
                done.exception()  # Observe errors even after the HTTP client disconnects.

        # A cancelled HTTP request cannot stop a running thread. Hold its slot
        # through completion so disconnects cannot bypass the worker bound.
        task.add_done_callback(release)
        return await asyncio.shield(task)

    async def drain(self):
        await asyncio.gather(*self.pending.values(), return_exceptions=True)
