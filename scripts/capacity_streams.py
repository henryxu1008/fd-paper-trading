"""Offline fan-out workload, colocated or driven by isolated loopback processes."""

import asyncio
import base64
import gzip
import multiprocessing
from contextlib import AsyncExitStack, asynccontextmanager
from functools import lru_cache
from math import ceil
from time import perf_counter
from types import SimpleNamespace

import aiohttp
import orjson

from capacity_workload import API, Participant, require
from fd_paper_trading import venue_loop


@lru_cache(maxsize=2)
def public_tick(frame):
    # All sockets still read and compare every byte. Avoid parsing the same
    # 240 candles 500 times within a load process.
    payload = orjson.loads(gzip.decompress(frame) if isinstance(frame, bytes) else frame)
    require(payload.keys() == {"market"}, "unexpected public frame")
    if isinstance(frame, bytes):
        require(len(payload["market"].get("detail", {}).get("candles", ())) == 240, "incomplete public candles")
    return payload["market"]["time"]


@lru_cache(maxsize=2)
def _market_tick(encoded: str):
    # The cache key is the complete public field, never an owner or
    # sequence. Every private envelope is still parsed and checked.
    return public_tick(base64.b64decode(encoded, validate=True))


class Subscription:
    def __init__(self, owner=None):
        self.owner = owner
        self.sequence = None
        self.deltas = 0
        self.ready = asyncio.Event()
        self.frames = self.updates = self.last_tick = self.max_gap = 0
        self.updated = self.max_stall = 0

    def stall(self, now):
        return max(self.max_stall, now - self.updated)

    def tick(self, frame):
        if self.owner is None:
            return public_tick(frame)
        payload = orjson.loads(frame)
        delta = "account_delta" in payload
        key = "account_delta" if delta else "account"
        require(payload.keys() == {"market_gzip", key}, "unexpected private frame")
        tick = _market_tick(payload["market_gzip"])
        account = payload[key]
        require(account["user"]["id"] == str(self.owner.uid), "wrong stream owner")
        sequence = account["sequence"]
        require(self.sequence is None or sequence >= self.sequence, "regressing private sequence")
        if delta:
            require(sequence == self.sequence and "history" not in account, "invalid private delta")
        else:
            require(account["history"]["entries"][0]["sequence"] == sequence, "incomplete private frame")
        self.sequence = sequence
        self.deltas += int(delta)
        return tick

    async def read(self, client, started):
        async with client.ws_connect(API + "/stream?symbol=BTCUSDT") as ws:
            hello = {"type": "subscribe"}
            if self.owner:
                hello.update(token=self.owner.headers["Authorization"].split()[1], delta=True,
                             encoding="market-gzip")
            else:
                hello["encoding"] = "gzip"
            await ws.send_json(hello)
            receive = ws.receive_str if self.owner else ws.receive_bytes
            last = perf_counter()
            while True:
                tick = self.tick(await receive(timeout=15))
                now = perf_counter()
                require(tick >= self.last_tick, "regressing market")
                if started.is_set():
                    self.frames += 1
                    self.updates += tick > self.last_tick
                    self.max_gap = max(self.max_gap, now - last)
                    self.max_stall = self.stall(now)
                if tick > self.last_tick or not started.is_set():
                    self.updated = now
                self.last_tick, last = tick, now
                self.ready.set()


def market_stats(subscriptions, end):
    return dict(subscriptions=sum(s.frames >= 2 and s.updates > 0 for s in subscriptions),
                frames=sum(s.frames for s in subscriptions),
                min_frames=min(s.frames for s in subscriptions), min_updates=min(s.updates for s in subscriptions),
                max_stall_ms=round(max(s.stall(end) for s in subscriptions) * 1000, 2),
                max_gap_ms=round(max(s.max_gap for s in subscriptions) * 1000, 2))


async def _command(pipe, name):
    while not pipe.poll():
        await asyncio.sleep(.01)
    command, values = pipe.recv()
    require(command == name, "unexpected driver command")
    return values


async def _snapshot(assignments, subscriptions, targets):
    # Freeze frame coverage, gaps and deltas before waiting for any final
    # notification. An idle tail cannot repair a missing in-window update.
    end = perf_counter()
    market = market_stats(subscriptions, end)
    watched = {i: sub for (i, _), sub in zip(assignments, subscriptions, strict=True) if sub.owner}
    private = [(i, dict(sequence=s.sequence, deltas=s.deltas, frames=s.frames, updates=s.updates,
                        last_tick=s.last_tick, updated=s.updated, max_gap=s.max_gap, max_stall=s.max_stall))
               for i, s in watched.items()]
    if targets is not None:
        market["private_pending_at_end"] = sum(s.sequence != targets[i] for i, s in watched.items())
        while any(s.sequence < targets[i] for i, s in watched.items()) and perf_counter() - end < 5:
            await asyncio.sleep(.02)
        market["private_drain_ms"] = round((perf_counter() - end) * 1000, 2)
        for i, row in private:
            row["sequence"] = watched[i].sequence
    return market, private


async def _run(pipe, ports, assignments):
    started = asyncio.Event()
    subscriptions = [Subscription(owner) for _, owner in assignments]
    async with AsyncExitStack() as stack:
        clients = [await stack.enter_async_context(aiohttp.ClientSession(
            base_url=f"http://127.0.0.1:{port}", trust_env=False,
            connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=40),
        )) for port in ports]
        async with asyncio.TaskGroup() as tasks:
            running = []
            for offset in range(0, len(subscriptions), 16):
                batch = subscriptions[offset:offset + 16]
                for i, sub in enumerate(batch, offset):
                    client = clients[assignments[i][0] % len(clients)]
                    running.append(tasks.create_task(sub.read(client, started)))
                await asyncio.gather(*(s.ready.wait() for s in batch))
            pipe.send("ready")
            await _command(pipe, "begin")
            # Admission and warming frames must never count as measured deltas.
            for sub in subscriptions:
                sub.deltas = 0
            started.set()
            pipe.send("started")
            targets = await _command(pipe, "finish")
            # Send only counters and indices. Never return tokens or accounts.
            market, private = await _snapshot(assignments, subscriptions, targets)
            for task in running:
                task.cancel()
            await asyncio.to_thread(pipe.send, (market, private))


def _process(pipe):
    with pipe:
        ports, assignments = pipe.recv()
        venue_loop.run(_run(pipe, ports, assignments))


async def _response(pipe):
    try:
        return await asyncio.to_thread(pipe.recv)
    except (EOFError, OSError):
        raise RuntimeError("capacity stream worker stopped without a complete response") from None


class _Driver:
    def __init__(self, pipes, owners):
        self.pipes = pipes
        self.owners = owners
        self.finishing = False

    async def _round(self, command, values=None):
        async with asyncio.timeout(30):
            await asyncio.gather(*(asyncio.to_thread(p.send, (command, values)) for p in self.pipes))
            return await asyncio.gather(*(_response(p) for p in self.pipes))

    async def begin(self):
        require(all(x == "started" for x in await self._round("begin")), "incomplete stream start")

    async def finish(self, *, settle=False):
        self.finishing = True
        targets = [len(owner.effects) + 1 for owner in self.owners] if settle else None
        reports = await self._round("finish", targets)
        market, private = _combine(reports, self.owners)
        if settle:
            market["private_pending_at_end"] = sum(m["private_pending_at_end"] for m, _ in reports)
            market["private_drain_ms"] = max(m["private_drain_ms"] for m, _ in reports)
        return market, private

    async def watch(self, jobs):
        # Interrupt a long trial promptly on disconnect or invalid payload.
        while not self.finishing:
            require(all(job.is_alive() for job in jobs), "stream load process failed")
            await asyncio.sleep(.25)


def _combine(reports, owners):
    samples = [report for report, _ in reports]
    market = {k: f(d[k] for d in samples) for k, f in (
        ("frames", sum), ("subscriptions", sum), ("min_frames", min),
        ("min_updates", min), ("max_stall_ms", max), ("max_gap_ms", max))}
    rows = sorted((item for _, part in reports for item in part), key=lambda row: row[0])
    require([i for i, _ in rows] == list(range(len(owners))), "incomplete private stream accounting")
    return market, [SimpleNamespace(owner=owners[i], **data) for i, data in rows]


def _stop(job, finished):
    if finished:
        job.join(15)
    if job.is_alive():
        job.terminate()
        job.join(5)
    if job.is_alive():
        job.kill()
        job.join(5)
    code = job.exitcode
    job.close()
    if finished:
        require(code == 0, "capacity stream worker failed to stop cleanly")


async def _launch(ctx, jobs, pipes, ports, assignments):
    pipe, child = ctx.Pipe()
    pipes.append(pipe)
    job = ctx.Process(target=_process, args=(child,), daemon=True)
    # Even Windows startup stays off the HTTP loop. Register a successfully
    # started child for cleanup if the parent is cancelled during spawn.
    pending = asyncio.create_task(asyncio.to_thread(job.start))
    try:
        await asyncio.shield(pending)
    finally:
        try:
            await pending
            jobs.append(job)
        finally:
            child.close()
    await asyncio.to_thread(pipe.send, (list(ports), assignments))


@asynccontextmanager
async def remote_streams(ports, people, profile):
    """Spawn fresh event loops, shard sockets, and start only after every handshake."""
    require(ports and all(type(p) is int and 0 < p < 65536 for p in ports), "invalid local reader port")
    owners = people[:profile.private] + people[:profile.extra_tabs]
    require(len(owners) == profile.private + profile.extra_tabs <= profile.streams, "missing stream users")
    ctx = multiprocessing.get_context("spawn")
    jobs, pipes = [], []
    # Stride coprime to the usual 3 replicas so both drivers exercise all of them.
    count = max(1, ceil(profile.streams / 1250))
    finished = False
    try:
        async with asyncio.timeout(180):
            for slot in range(count):
                assignments = [(i, Participant(owners[i].uid, owners[i].headers) if i < len(owners) else None)
                               for i in range(slot, profile.streams, count)]
                await _launch(ctx, jobs, pipes, ports, assignments)
            ready = await asyncio.gather(*(_response(pipe) for pipe in pipes))
            require(all(x == "ready" for x in ready), "incomplete stream admission")
        driver = _Driver(pipes, owners)
        async with asyncio.TaskGroup() as group:
            watcher = group.create_task(driver.watch(jobs))
            yield driver
            watcher.cancel()
            require(driver.finishing, "stream load ended before final validation")
        finished = driver.finishing
    finally:
        try:
            await asyncio.gather(*(asyncio.to_thread(_stop, job, finished) for job in jobs))
        finally:
            for pipe in pipes:
                pipe.close()
