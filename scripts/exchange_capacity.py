"""Offline mixed load on one loopback Uvicorn worker and a disposable PostgreSQL."""
import argparse
import asyncio
import json
import os
import platform
import re
import secrets
import socket
import sys
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from time import perf_counter, process_time

import aiohttp
import orjson
import uvicorn
from sqlalchemy import event

from capacity_workload import API, Workload, audit, require, seed, warmup
from exchange_resilience import TICK, VENUE, checkout_revision, paper_app
from fd_paper_trading.paper_exchange.database_backup import IMAGE, isolated, pin_local_docker


@dataclass(frozen=True)
class Profile:
    enrolled: int
    active: int
    streams: int
    rounds: int
    period_seconds: int


PROFILES = {
    "smoke": Profile(8, 4, 8, 2, 3),
    "burst": Profile(1000, 100, 500, 2, 15),
    "soak": Profile(1000, 100, 500, 60, 30),
}


class Monitor:
    """Count actual overlapping API calls and driver time. Never persist SQL or parameters."""

    def __init__(self, app):
        self.app = app
        self.peak_orders = self.orders = self.peak_pool = self.queries = 0
        self.connects = 0
        self.slow = Counter()
        self.elapsed = self.longest = 0

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["path"] != API + "/orders"
                or (b"x-probe-operation", b"place") not in scope["headers"]):
            return await self.app(scope, receive, send)
        self.orders += 1
        self.peak_orders = max(self.peak_orders, self.orders)
        try:
            await self.app(scope, receive, send)
        finally:
            self.orders -= 1

    def before(self, conn, cursor, statement, params, context, many):
        context.probe_start = perf_counter()
        self.peak_pool = max(self.peak_pool, conn.engine.pool.checkedout())

    def connected(self, connection, record):
        self.connects += 1

    def after(self, conn, cursor, statement, params, context, many):
        ms = (perf_counter() - context.probe_start) * 1000
        self.queries += 1
        self.elapsed += ms
        self.longest = max(self.longest, ms)
        if ms >= 100:
            table = re.search(r"\b(?:FROM|UPDATE|INTO)\s+(exchange_\w+|users)\b", statement)
            self.slow[table[1] if table else "other"] += 1

    @contextmanager
    def observe(self, engine):
        event.listen(engine, "connect", self.connected)
        event.listen(engine, "before_cursor_execute", self.before)
        event.listen(engine, "after_cursor_execute", self.after)
        try:
            yield
        finally:
            event.remove(engine, "connect", self.connected)
            event.remove(engine, "before_cursor_execute", self.before)
            event.remove(engine, "after_cursor_execute", self.after)

    def stats(self):
        return dict(statements=self.queries, peak_connections=self.peak_pool, new_connections=self.connects,
                    mean_ms=round(self.elapsed / self.queries, 2), max_ms=round(self.longest, 2),
                    slow_100ms=sum(self.slow.values()), slow_by_table=dict(self.slow))


@asynccontextmanager
async def loopback(monitor):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(monitor, lifespan="off", access_log=False, log_level="error",
                                ws="websockets-sansio", interface="asgi3", timeout_graceful_shutdown=5,
                                timeout_keep_alive=45)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    require(not task.done(), "server failed to start")
                    await asyncio.sleep(0.01)
            async with aiohttp.ClientSession(
                base_url=f"http://127.0.0.1:{port}", trust_env=False,
                connector=aiohttp.TCPConnector(limit=0, keepalive_timeout=45),
                timeout=aiohttp.ClientTimeout(total=40),
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await task


@lru_cache(maxsize=2)
def public_tick(frame):
    # All 500 sockets still read and compare every byte. Avoid parsing the same
    # 240 candles 500 times on the server's event loop inside the load driver.
    payload = orjson.loads(frame)
    require(payload.keys() == {"market"}, "unexpected public frame")
    return payload["market"]["time"]


class Subscription:
    def __init__(self):
        self.ready = asyncio.Event()
        self.frames = self.updates = self.last_tick = self.max_gap = 0
        self.updated = self.max_stall = 0

    def stall(self, now):
        return max(self.max_stall, now - self.updated)

    async def read(self, client, started):
        async with client.ws_connect(API + "/stream?symbol=BTCUSDT") as ws:
            await ws.send_json({"type": "subscribe"})
            last = perf_counter()
            while True:
                tick = public_tick(await ws.receive_str(timeout=15))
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


async def exercise(state, client, profile, monitor, people):
    subscriptions = [Subscription() for _ in range(profile.streams)]
    workload = Workload(client, state)
    started = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        tasks = []
        # Bound the handshake burst. All subscriptions must be live before the first order.
        async with asyncio.timeout(90):
            for offset in range(0, len(subscriptions), 25):
                batch = subscriptions[offset:offset + 25]
                tasks.extend(group.create_task(s.read(client, started)) for s in batch)
                await asyncio.gather(*(s.ready.wait() for s in batch))
        await warmup(client, people[:profile.active])
        start, cpu = perf_counter(), process_time()
        late = 0
        started.set()
        with monitor.observe(state.db.engine.sync_engine):
            for index in range(profile.rounds):
                async with asyncio.TaskGroup() as trades:
                    for i, person in enumerate(people[:profile.active]):
                        trades.create_task(workload.trade(person, (i + index) % 2 == 0))
                deadline = start + (index + 1) * profile.period_seconds
                late += perf_counter() > deadline
                # Windows event-loop timers can wake one clock tick early.
                while (remaining := deadline - perf_counter()) > 0:
                    await asyncio.sleep(max(0.01, remaining))
                if index == 0 or (index + 1) % 5 == 0:
                    print(f"Round {index + 1}/{profile.rounds}, {sum(s.frames for s in subscriptions)} frames, "
                          f"peak placements {monitor.peak_orders}, late rounds {late}, "
                          f"max place {max(workload.samples['place']):.0f} ms, new connections {monitor.connects}",
                          file=sys.stderr, flush=True)
        end = perf_counter()
        seconds, cpu_seconds = end - start, process_time() - cpu
        for task in tasks:
            task.cancel()

    active = sum(bool(p.effects) for p in people)
    live = sum(s.frames >= 2 and s.updates > 0 for s in subscriptions)
    return dict(duration_seconds=round(seconds, 3), active=active, process_cpu_seconds=round(cpu_seconds, 2),
                late_rounds=late,
                http=dict(workload.stats(seconds), peak_server_order_requests=monitor.peak_orders),
                sql=monitor.stats(), market=dict(subscriptions=live, frames=sum(s.frames for s in subscriptions),
                    min_frames=min(s.frames for s in subscriptions), min_updates=min(s.updates for s in subscriptions),
                    max_stall_ms=round(max(s.stall(end) for s in subscriptions) * 1000, 2),
                    max_gap_ms=round(max(s.max_gap for s in subscriptions) * 1000, 2)))


def validate(profile, report):
    """A partial, idle or duplicated run must never be promoted as a baseline."""
    market, http, ledger = report["market"], report["http"], report["ledger"]
    seconds = profile.rounds * profile.period_seconds
    count = profile.active * profile.rounds
    require(report["duration_seconds"] >= seconds and report["active"] == profile.active,
            f"insufficient duration or participants: {report['duration_seconds']}s, {report['active']} active")
    require(market["subscriptions"] == profile.streams and market["max_stall_ms"] < 15000
            and market["min_frames"] >= seconds // 3
            and market["min_updates"] >= seconds // 6, "insufficient sustained market updates")
    require(http["peak_clients"] == profile.active and http["peak_server_order_requests"] == profile.active,
            f"order concurrency missed: client={http['peak_clients']} server={http['peak_server_order_requests']}")
    if profile == PROFILES["soak"]:
        require(report["late_rounds"] == 0 and report["duration_seconds"] < seconds + profile.period_seconds,
                "soak cadence missed")
    expected = dict(place=count, replay=count, lookup=count, cancel=count // 2, portfolio=count)
    require(not http["errors"] and {k: v["count"] for k, v in http["latency"].items()} == expected,
            "incomplete HTTP workload")
    require(ledger == dict(wallets=profile.enrolled, command_effects=count + count // 2,
                           duplicates=0, differences=0), "inconsistent ledger")
    # Budget per complete place/replay/lookup/(cancel)/portfolio workflow,
    # including session touches and hourly observations at period boundaries.
    require(0 < report["sql"]["statements"] <= 38 * count, "SQL budget exceeded")


async def run(url, profile):
    async with paper_app(url) as app:
        state = app.state
        require(state.exchange_tape.name == VENUE and not state.public_quotes, "expected synthetic tape")
        epoch = perf_counter()
        state.exchange_clock = lambda: TICK + int(perf_counter() - epoch)
        monitor = Monitor(app)
        async with loopback(monitor) as client:
            people = await seed(state, client, profile.enrolled, profile.active)
            report = await exercise(state, client, profile, monitor, people)
        report["ledger"] = await audit(state, people)
        validate(profile, report)
        report["environment"] = dict(system=platform.system(), python=platform.python_version(),
                                     postgres=IMAGE, pool_size=state.settings.db_pool_size,
                                     max_overflow=state.settings.db_max_overflow)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="smoke")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    profile = PROFILES[args.profile]
    if args.report:
        # Invalidate any previous result even if startup fails or the run is interrupted.
        args.report.write_text(json.dumps(dict(profile=args.profile, status="incomplete")) + "\n", encoding="utf-8")
    os.environ.update(FD_EXCHANGE_PEAK_SECONDS="", FD_EXCHANGE_TARGET="", FD_EXCHANGE_RELEASE="",
                      FD_EXCHANGE_WORKSPACE_ID="", FD_VENUE_EVIDENCE_FILE="", FD_VENUE_EXECUTION="0", FD_EXCHANGE_VAULT="", FD_VENUE_ACCOUNTS_FILE="",
                      FD_SANDBOX_BINANCE_ENABLED="0", FD_SANDBOX_OKX_ENABLED="0",
                      JWT_SECRET=secrets.token_hex(32), JWT_EXPIRY_MINUTES="60")
    pin_local_docker()
    revision = checkout_revision() if args.profile == "soak" or os.environ.get("GITHUB_ACTIONS") else None
    with isolated(VENUE) as (_, url):
        result = asyncio.run(run(url, profile))
    if revision:
        require(checkout_revision() == revision, "checkout changed during run")
    payload = json.dumps(dict(profile=args.profile, target=asdict(profile), revision=revision, status="passed", **result),
                         indent=2, sort_keys=True)
    if args.report:
        args.report.write_text(payload + "\n", encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
