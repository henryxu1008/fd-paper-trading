"""Single-leader, opt-in private streams. No publications, placements or cancellations."""
import asyncio
import random
from time import monotonic

from . import access
from .venue_client_transport import VenueError, require
from .venue_refresh import Source, sources

# One invalidation bit per account, independent of message rate. A quiet
# connection still needs a fresh REST snapshot and a periodic missing-order check.
COALESCE = 2
QUIET_SYNC = 45
STALE = 90


class Stream:
    def __init__(self, state, source, slots):
        self.state, self.source, self.slots = state, source, slots
        self.started = monotonic()
        self.phase = "connecting"
        self.changed = asyncio.Event()
        self.orders = False
        self.pending = {}
        self.synced_at = self.last_event = self.last_ok = None
        self.reconnects = self.updates = 0
        self.task = None

    def status(self):
        phase = self.phase
        last_check = self.last_ok if self.last_ok is not None else self.started
        # Compare the deadline itself. Subtracting two monotonic readings
        # can round the elapsed time just below the expiry boundary.
        if phase in ("connecting", "recovering", "live") and monotonic() >= last_check + STALE:
            phase = "delayed"
        return dict(phase=phase, synced_at=self.synced_at, last_event=self.last_event,
                    reconnects=self.reconnects, updates=self.updates)

    def notify(self, kind, observations=()):
        # Invalidate synchronously, even for a balance-only update or a new
        # open order with no fill evidence. The REST worker may be coalescing.
        self.phase = "recovering"
        if kind != "connected":
            self.last_event = access.now()
            self.updates += 1
        for receipt in observations:
            old = self.pending.get(receipt.key)
            if old and old.status != "partial" and not old.verified(receipt.status, receipt.filled):
                # A late partial cannot supersede a terminal observation.
                if receipt.status == "partial" and old.filled >= receipt.filled:
                    continue
                raise VenueError("conflict")
            if old and receipt.filled < old.filled:
                require(receipt.status == "partial", "conflict")
                continue
            require(old or len(self.pending) < 512, "limit")
            self.pending[receipt.key] = receipt
        self.orders |= kind != "account"
        self.changed.set()

    async def reconcile(self):
        await self.changed.wait()
        while True:
            require(self.state.exchange_runtime.leader, "disabled")
            async with self.slots:
                orders, self.orders = self.orders, False
                self.changed.clear()
                checked = monotonic()
                try:
                    pending = tuple(self.pending.values())
                    ready = await self.source.refresh(self.state, orders, pending)
                except VenueError as error:
                    if error.code != "busy":
                        raise
                    ready = False
            if ready:
                for receipt in pending:
                    if self.pending.get(receipt.key) == receipt:
                        self.pending.pop(receipt.key)
                # A second event during a catch-up must be read before opening the gate.
                if not self.changed.is_set():
                    self.synced_at, self.last_ok = access.now(), checked
                    self.phase = "live"
            else:
                self.phase = "recovering"
                self.orders |= orders
            await asyncio.sleep(COALESCE)
            try:
                await asyncio.wait_for(self.changed.wait(), QUIET_SYNC if ready else 5)
            except TimeoutError:
                self.orders = True

    async def run(self):
        failures = 0
        try:
            while self.state.exchange_runtime.leader:
                self.changed.clear()
                started = monotonic()
                try:
                    async with self.slots:
                        client = await self.source.authorize(self.state)
                    # A lost socket cancels a pending refresh. Reconnect from
                    # the durable cursor after all previous work has stopped.
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(self.reconcile())
                        await client.listen(self.notify)
                        raise VenueError("disconnected")
                except Exception:
                    # Do not log provider messages or exception groups.
                    self.phase = "retrying"
                    self.reconnects += 1
                    if self.last_ok is not None and self.last_ok >= started:
                        failures = 0
                    failures = min(failures + 1, 6)
                    await asyncio.sleep(min(60, 2 ** failures) + random.random())
        finally:
            self.phase = "stopped"


class Streams:
    def __init__(self, runtime):
        self.runtime = runtime
        self.workers = {}
        self.slots = asyncio.Semaphore(4)

    async def _retire(self, keys):
        tasks = [self.workers.pop(k).task for k in keys]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self):
        await self._retire(list(self.workers))

    async def reconcile(self):
        runtime = self.runtime
        try:
            wanted = await sources(runtime.state)
        except Exception:
            # An unreadable or invalid configuration revokes existing sockets.
            await self.stop()
            raise
        await self._retire([k for k, w in self.workers.items() if k not in wanted or w.task.done()])
        if not runtime.leader or not runtime.scheduler:
            await self.stop()
            return 0, 0
        for key in wanted - self.workers.keys():
            worker = Stream(runtime.state, key, self.slots)
            worker.task = asyncio.create_task(worker.run())
            runtime._leased.add(worker.task)
            worker.task.add_done_callback(runtime._leased.discard)
            self.workers[key] = worker
        failures = sum(w.status()["phase"] in ("delayed", "retrying") for w in self.workers.values())
        return len(wanted), failures

    def status(self, key):
        worker = self.workers.get(key)
        if worker and self.runtime.leader and not worker.task.done():
            return worker.status()
        return {"phase": "stopped"}


def _status(state, source):
    streams = getattr(getattr(state, "exchange_runtime", None), "streams", None)
    return streams.status(source) if streams else {"phase": "stopped"}


def live_status(state, account):
    return _status(state, Source.live(account)) if account.private_stream else None


def sandbox_status(state, owner, conn):
    if conn and conn.private_stream:
        return _status(state, Source.sandbox(owner, conn))
    return None
