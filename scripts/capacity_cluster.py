"""Exercise the actual read-replica supervisor and PgQueuer worker on loopback."""
import asyncio
import multiprocessing
from contextlib import AsyncExitStack, asynccontextmanager
from time import perf_counter
from uuid import uuid4

import aiohttp
from sqlalchemy import text

from fd_paper_trading import venue_loop

from capacity_workload import API, http_pool, require
from exchange_resilience import TICK, VENUE

LANES = 4


class _ParentClosed:
    """Level-triggered stop for every lane, including when the harness exits abruptly."""

    def __init__(self, pipe):
        self.pipe = pipe

    def is_set(self):
        try:
            return self.pipe.poll()  # EOF is readable on Unix.
        except BrokenPipeError:
            return True  # Windows PeekNamedPipe on EOF.


def _consumer(url, epoch, lifetime):
    from fd_paper_trading.paper_exchange.ops_cli import worker
    from fd_paper_trading.persistence.base import create_database

    async def run():
        db = create_database(url, pool_size=LANES + 1, max_overflow=0)
        try:
            await worker(db, VENUE, lanes=LANES, stop=_ParentClosed(lifetime),
                         clock=lambda: TICK + int(perf_counter() - epoch))
        finally:
            await db.engine.dispose()

    with lifetime:
        venue_loop.run_accounting_worker(run())


@asynccontextmanager
async def consumers_pool(state, count, epoch):
    ctx = multiprocessing.get_context("spawn")
    url = state.db.engine.url.render_as_string(hide_password=False)
    jobs, lifetimes = [], []
    try:
        for _ in range(count):
            # Private, one-way lifetime pipes avoid cross-process semaphore
            # acquisition on every poll of every PgQueuer lane.
            child, parent = ctx.Pipe(duplex=False)
            lifetimes.append(parent)
            with child:
                proc = ctx.Process(target=_consumer, args=(url, epoch, child), daemon=True)
                proc.start()
            jobs.append(proc)
        yield jobs
    finally:
        for parent in lifetimes:
            parent.close()
        await asyncio.gather(*(asyncio.to_thread(p.join, 15) for p in jobs))
        for p in jobs:
            if p.is_alive():
                p.terminate()
                await asyncio.to_thread(p.join, 5)
    require(all(p.exitcode == 0 for p in jobs), "accounting worker failed to stop cleanly")


async def _health(client):
    async with client.get("/health", timeout=aiohttp.ClientTimeout(total=3)) as response:
        response.raise_for_status()
        status = await response.json()
        require(status["mode"] == "read_replica" and status["quotes"] == VENUE, "unexpected service")
        return status


async def _restart(children, clients):
    # Fail a single reader before the timed run. The other must continue
    # serving while the actual supervisor recovers the same listener.
    port = next(iter(children))
    original = children[port]
    start = perf_counter()
    original.terminate()
    async with asyncio.timeout(65):
        await _health(clients[1])
        while children[port] is original:
            await asyncio.sleep(.1)
        while True:
            try:
                await _health(clients[0])
                break
            except (aiohttp.ClientError, TimeoutError):
                await asyncio.sleep(.2)
    return round((perf_counter() - start) * 1000)


@asynccontextmanager
async def cluster(state, profile, epoch, consumers):
    from fd_paper_trading.api.replica import HTTP_IDLE_SECONDS, serve_replicas

    async with AsyncExitStack() as stack:
        children = await stack.enter_async_context(serve_replicas(state, [0] * profile.replicas, clock=(TICK, epoch)))
        clients = [await stack.enter_async_context(aiohttp.ClientSession(
            base_url=f"http://127.0.0.1:{port}", trust_env=False,
            connector=http_pool(HTTP_IDLE_SECONDS),
            timeout=aiohttp.ClientTimeout(total=30))) for port in children]
        restart = await _restart(children, clients)
        pids = {p.pid for p in children.values()}
        require(len(pids) == profile.replicas, "missing independent reader")
        for client in clients:
            async with client.post(API + "/orders", json={}) as response:
                require(response.status in (404, 405), "reader must not expose order submission")
        stats = dict(readers=len(pids), restart_ms=restart, consumers=len(consumers), lanes=LANES,
                     passive_reads=0)
        yield clients, stats, list(children)
        after = await asyncio.gather(*(_health(client) for client in clients))
        require({p.pid for p in children.values() if p.is_alive()} == pids, "reader exited under load")
        require(all(p.is_alive() for p in consumers), "accounting worker exited under load")
        stats["notifications_min"] = min(r["received"] for r in after)
        stats["reconnects"] = sum(r["reconnects"] for r in after)
        async with state.db.session_factory() as db:
            stats["active_lanes"] = await db.scalar(text(
                "SELECT count(*) FROM exchange_work.audit_totals WHERE processed > 0"))
            stats["checked"] = await db.scalar(text(
                "SELECT coalesce(sum(processed),0)::bigint FROM exchange_work.audit_totals"))


async def passive_reads(clients, people, duration):
    """One authenticated owner read per non-stream user each round, evenly paced."""
    async def check(person, i):
        request_id = str(uuid4())
        async with clients[i % len(clients)].get(API + "/commands/" + request_id, headers=person.headers) as r:
            r.raise_for_status()
            require(await r.json() == dict(owner_id=str(person.uid), request_id=request_id, result=None),
                    "wrong read-only user or command")

    start = perf_counter()
    # Keep a bounded trickle of reads during and after the order burst.
    for offset in range(0, len(people), 16):
        await asyncio.sleep(max(0, start + .8 * duration * offset / len(people) - perf_counter()))
        await asyncio.gather(*(check(person, i) for i, person in enumerate(people[offset:offset + 16], offset)))
    return len(people)


def validate_cluster(profile, report):
    c = report["cluster"]
    require(c["readers"] == profile.replicas and 0 < c["restart_ms"] < 65000
            and c["notifications_min"] > 0 and c["reconnects"] == 0,
            "missing reader restart or cross-process update")
    # Each fixed, non-restarting process has exactly LANES unique IDs in a
    # fresh database. Require more work-bearing IDs than N-1 processes own.
    require(c["consumers"] == profile.consumers and c["checked"] >= profile.enrolled
            and (profile.consumers - 1) * LANES < c["active_lanes"] <= profile.consumers * LANES,
            "missing PgQueuer activity")
    require(c["observed_hours"] >= 1 + (profile.period_seconds * profile.rounds) // 3600
            and c["equity_points"] == c["observed_hours"] * profile.private,
            "missing hourly observation for a replica subscriber")
    require(c["online"] == profile.online and c["passive_reads"] == (profile.online - profile.private) * profile.rounds
            and c["receipt_reads"] == profile.active * profile.rounds, "incomplete authenticated reader traffic")
