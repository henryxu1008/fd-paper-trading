"""Offline mixed load on one loopback Uvicorn worker and a disposable PostgreSQL."""
import argparse
import asyncio
import gc
import json
import os
import platform
import re
import secrets
import socket
import sys
from collections import Counter
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from math import isfinite
from pathlib import Path
from time import perf_counter, process_time

import aiohttp
import uvicorn
from sqlalchemy import event, func, select, text

from capacity_arrival import load_process, validate_arrival
from capacity_cluster import cluster, consumers_pool, passive_reads, validate_cluster
from capacity_ladder import review as review_ladder, sample_pressure
from capacity_streams import Subscription, market_stats, public_tick, remote_streams
from capacity_workload import API, Workload, audit, distribution, http_pool, require, seed, warmup
from exchange_batch import batch_id, same
from exchange_resilience import TICK, VENUE, checkout_revision, paper_app
from fd_paper_trading import venue_loop
from fd_paper_trading.paper_exchange.database_backup import IMAGE, isolated, pin_local_docker
from fd_paper_trading.paper_exchange.models import EquityPoint
from fd_paper_trading.paper_exchange.telemetry import FOLLOWUP_PHASES, ORDER_PHASES, observe_order_phases


@dataclass(frozen=True)
class Profile:
    enrolled: int
    active: int
    streams: int
    rounds: int
    period_seconds: int
    private: int = 0
    extra_tabs: int = 0
    online: int = 0
    replicas: int = 0
    consumers: int = 0
    paced: bool = False


PRIMARY_IDLE_SECONDS = venue_loop.HTTP_IDLE_SECONDS

PROFILES = {
    "mixed": Profile(64, 12, 24, 3, 10, private=12, extra_tabs=2),
    "smoke": Profile(8, 4, 8, 2, 3),
    "burst": Profile(1000, 100, 500, 2, 15),
    "soak": Profile(1000, 100, 500, 60, 30),
    "arrival": Profile(80, 48, 30, 2, 12, private=12, online=60, replicas=2, consumers=1, paced=True),
    "sustained": Profile(10000, 600, 2500, 120, 30, private=500, online=1000, replicas=3,
                         consumers=3, paced=True),
    "cluster": Profile(48, 8, 30, 2, 12, private=10, online=20, replicas=2, consumers=1),
    "scale": Profile(10000, 200, 2500, 3, 30, private=500, online=1000, replicas=3, consumers=3),
    "endurance": Profile(1000, 200, 2500, 120, 30, private=500, online=1000, replicas=3, consumers=2),
}

# Keep the same database size, background reads, authenticated streams,
# topology and six-second account rotation at each independent rate.
LADDER = tuple(replace(PROFILES["arrival"], active=rate * 6, period_seconds=6, rounds=4)
               for rate in (2, 4, 8))


def cpu_context():
    """Report CPU visibility, not a guarantee of dedicated processor time."""
    model = None
    if sys.platform == "linux":
        try:
            with Path("/proc/cpuinfo").open(encoding="utf8", errors="replace") as info:
                model = next((line.partition(":")[2].strip() for line in info
                              if line.partition(":")[0].strip() == "model name"), None)
        except OSError:
            pass
    elif sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                model = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    return dict(model=model or platform.processor() or None, logical=os.cpu_count(), affinity=affinity)


class Monitor:
    """Count actual overlapping API calls and driver time. Never persist SQL or parameters."""

    def __init__(self, app):
        self.app = app
        self.peak_orders = self.orders = self.peak_pool = self.queries = 0
        self.round_peak = 0
        self.half_bursts = []
        self._halfway = None
        self.placement_ms = []
        self.connects = 0
        self.collections = 0
        self.gc_ms = self.gc_peak = self.gc_start = 0
        self.slow = Counter()
        self.phases = {name: [] for name in ORDER_PHASES + FOLLOWUP_PHASES}
        self.operations = {name: [] for name in ("place", "cancel", "portfolio")}
        self.current = ContextVar("measured_trade", default=None)
        self.wallet_locks = []
        self.inbox_reads = 0
        self.elapsed = self.longest = 0

    def start_round(self, active):
        self.round_peak = 0
        self._halfway = len(self.placement_ms) + (active + 1) // 2
        self._start_wall = perf_counter()
        self._start_cpu = process_time()

    async def __call__(self, scope, receive, send):
        operation = None
        if scope["type"] == "http":
            path, headers = scope["path"], scope["headers"]
            if path == API + "/orders" and (b"x-probe-operation", b"place") in headers:
                operation = "place"
            elif path == API + "/portfolio" and (b"x-probe-operation", b"portfolio") in headers:
                operation = "portfolio"
            elif path.endswith("/cancel") and (b"x-probe-operation", b"cancel") in headers:
                operation = "cancel"
        if operation is None:
            return await self.app(scope, receive, send)
        if operation == "place":
            arrived = perf_counter()
            self.orders += 1
            self.round_peak = max(self.round_peak, self.orders)
            self.peak_orders = max(self.peak_orders, self.orders)
        count = Counter()
        token = self.current.set(count)
        try:
            with observe_order_phases(self.timing):
                await self.app(scope, receive, send)
        finally:
            self.current.reset(token)
            self.operations[operation].append(count["sql"])
            if operation == "place":
                self.orders -= 1
                finished = perf_counter()
                self.placement_ms.append((finished - arrived) * 1000)
                if len(self.placement_ms) == self._halfway:
                    # Includes the co-located HTTP driver and other tasks.
                    # Do not conflate this with per-order client latency.
                    self.half_bursts.append(dict(
                        wall_ms=round((finished - self._start_wall) * 1000, 2),
                        cpu_ms=round((process_time() - self._start_cpu) * 1000, 2),
                    ))

    def timing(self, name, elapsed):
        self.phases[name].append(elapsed * 1000)

    def samples(self, names):
        return {k: distribution(self.phases[k]) for k in names if self.phases[k]}

    def order_phases(self):
        return self.samples(ORDER_PHASES)

    def before(self, conn, cursor, statement, params, context, many):
        if (current := self.current.get()) is not None:
            current["sql"] += 1
        context.probe_start = perf_counter()
        self.peak_pool = max(self.peak_pool, conn.engine.pool.checkedout())

    def connected(self, connection, record):
        self.connects += 1

    def after(self, conn, cursor, statement, params, context, many):
        # The scheduler and authenticated sockets run during warmup too.
        # A statement already in flight when the listeners attach has no start.
        if not hasattr(context, "probe_start"):
            return
        ms = (perf_counter() - context.probe_start) * 1000
        self.queries += 1
        # Driver elapsed includes execution and any lock wait, not pure blocked time.
        if "FROM exchange_wallets" in statement and ("FOR UPDATE" in statement or "FOR SHARE" in statement):
            self.wallet_locks.append(ms)
        if "FROM exchange_messages" in statement:
            self.inbox_reads += 1
        self.elapsed += ms
        self.longest = max(self.longest, ms)
        if ms >= 100:
            table = re.search(r"\b(?:FROM|UPDATE|INTO)\s+(exchange_\w+|users)\b", statement)
            self.slow[table[1] if table else "other"] += 1

    def collection(self, phase, info):
        if phase == "start":
            self.gc_start = perf_counter()
        elif self.gc_start:
            elapsed = (perf_counter() - self.gc_start) * 1000
            self.gc_peak = max(self.gc_peak, elapsed)
            self.gc_ms += elapsed
            self.collections += 1
            self.gc_start = 0

    def process(self):
        rss = None
        if sys.platform == "linux":
            from resource import RUSAGE_SELF, getrusage

            rss = getrusage(RUSAGE_SELF).ru_maxrss
        return dict(gc_threshold=gc.get_threshold(), collections=self.collections,
                    gc_ms=round(self.gc_ms, 2), longest_gc_ms=round(self.gc_peak, 2),
                    process_peak_rss_kib=rss)

    @contextmanager
    def observe(self, engine):
        gc.callbacks.append(self.collection)
        event.listen(engine, "connect", self.connected)
        event.listen(engine, "before_cursor_execute", self.before)
        event.listen(engine, "after_cursor_execute", self.after)
        try:
            yield
        finally:
            gc.callbacks.remove(self.collection)
            event.remove(engine, "connect", self.connected)
            event.remove(engine, "before_cursor_execute", self.before)
            event.remove(engine, "after_cursor_execute", self.after)

    def stats(self):
        per_request = {name: dict(count=len(values), total=sum(values), maximum=max(values, default=0))
                       for name, values in self.operations.items()}
        return dict(statements=self.queries, per_request=per_request, wallet_lock_queries=distribution(self.wallet_locks) if self.wallet_locks else None,
                    inbox_queries=self.inbox_reads, peak_connections=self.peak_pool, new_connections=self.connects,
                    mean_ms=round(self.elapsed / self.queries, 2), max_ms=round(self.longest, 2),
                    slow_100ms=sum(self.slow.values()), slow_by_table=dict(self.slow))


@asynccontextmanager
async def loopback(monitor):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        monitor.port = port
        config = uvicorn.Config(monitor, lifespan="off", access_log=False, log_level="error",
                                ws="websockets-sansio", ws_per_message_deflate=False, interface="asgi3", timeout_graceful_shutdown=5,
                                timeout_keep_alive=PRIMARY_IDLE_SECONDS)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    require(not task.done(), "server failed to start")
                    await asyncio.sleep(0.01)
            async with aiohttp.ClientSession(
                base_url=f"http://127.0.0.1:{port}", trust_env=False,
                connector=http_pool(PRIMARY_IDLE_SECONDS),
                timeout=aiohttp.ClientTimeout(total=40),
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await task


CHECKED = """
    SELECT count(*) FROM exchange_reconciliations r JOIN exchange_wallets w USING (user_id)
    WHERE w.sequence=r.verified_sequence AND r.report->>'ok'='true'
"""


def authenticated_users(people):
    return len({p.uid for p in people if p.headers.get("Authorization")})


async def exercise(state, client, profile, monitor, people, readers=(), stats=None, ports=None, epoch=None):
    workload = Workload(client, state, readers)
    started = asyncio.Event()
    remote = remote_streams(ports, people, profile) if readers else nullcontext()
    generator = (load_process(profile, people, [monitor.port, *ports], epoch)
                 if profile.paced else nullcontext())
    # Start the HTTP driver before opening any subscriptions. A cold spawn
    # must not block the writer loop while readers already expect updates.
    async with generator as arrivals, remote as driver, asyncio.TaskGroup() as group:
        tasks = []
        subscriptions = []
        if not readers:
            private = [Subscription(person) for person in people[:profile.private] + people[:profile.extra_tabs]]
            subscriptions = private + [Subscription() for _ in range(profile.streams - len(private))]
            async with asyncio.timeout(90):
                for offset in range(0, len(subscriptions), 25):
                    batch = subscriptions[offset:offset + 25]
                    tasks.extend(group.create_task(s.read(client, started)) for s in batch)
                    await asyncio.gather(*(s.ready.wait() for s in batch))
        await warmup(client, people[:profile.active])
        if driver:
            await driver.begin()
        for sub in subscriptions:
            sub.deltas = 0
        first_hour = state.exchange_clock() // 3600
        retries = state.order_reads
        recovered, batches, yielded = retries.recovered, retries.batches, retries.yielded
        parallel = retries.parallel
        start, cpu = perf_counter(), process_time()
        late = 0
        peaks = []
        started.set()
        with monitor.observe(state.db.engine.sync_engine):
            rates = group.create_task(arrivals(start, workload)) if arrivals else None
            pressure = group.create_task(sample_pressure(
                state.db.session_factory, start, profile.period_seconds * profile.rounds
            )) if profile in LADDER else None
            for index in range(profile.rounds):
                if not rates:
                    monitor.start_round(profile.active)
                async with asyncio.TaskGroup() as trades:
                    if readers:
                        passive = trades.create_task(passive_reads(
                            readers, people[profile.private:profile.online], profile.period_seconds))
                    if not rates:
                        for i, person in enumerate(people[:profile.active]):
                            trades.create_task(workload.trade(person, (i + index) % 2 == 0))
                if not rates:
                    peaks.append(monitor.round_peak)
                if readers:
                    stats["passive_reads"] += passive.result()
                deadline = start + (index + 1) * profile.period_seconds
                late += perf_counter() > deadline
                # Windows event-loop timers can wake one clock tick early.
                while (remaining := deadline - perf_counter()) > 0:
                    await asyncio.sleep(max(0.01, remaining))
                if rates:
                    if index == 0 or (index + 1) % 5 == 0:
                        print(f"Window {index + 1}/{profile.rounds}, server placements "
                              f"{len(monitor.placement_ms)}", file=sys.stderr, flush=True)
                elif index == 0 or (index + 1) % 5 == 0:
                    load = f"{len(readers)} replicas" if readers else f"{sum(s.frames for s in subscriptions)} frames"
                    phases = {k: v["p95_ms"] for k, v in monitor.order_phases().items()}
                    print(f"Round {index + 1}/{profile.rounds}, {load}, "
                          f"peak placements {monitor.peak_orders}, late rounds {late}, "
                          f"max place {max(workload.samples['place']):.0f} ms, new connections {monitor.connects}, "
                          f"place {distribution(workload.samples['place'])}, "
                          f"phase p95 ms {phases}",
                          file=sys.stderr, flush=True)
            arrival_report = await rates if rates else None
            resources = await pressure if pressure else None
            if arrival_report is not None:
                # Preserve aggregate diagnostics even if reconciliation later
                # rejects the run (e.g. a timeout after the server committed).
                print("Fixed-rate results", json.dumps(arrival_report), file=sys.stderr, flush=True)
        end = perf_counter()
        seconds, cpu_seconds = end - start, process_time() - cpu
        for task in tasks:
            task.cancel()
        if readers:
            # Snapshot progress before stopping readers or waiting for worker shutdown.
            async with state.db.session_factory() as db:
                at_stop = await db.scalar(text(CHECKED))
                # One point for each authenticated stream owner and hour.
                # The fixed synthetic start leaves at least 82 seconds of
                # the second hour during the endurance workload.
                last_hour = state.exchange_clock() // 3600
                points = await db.scalar(select(func.count()).select_from(EquityPoint).where(
                    EquityPoint.user_id.in_([p.uid for p in people[:profile.private]]),
                    EquityPoint.hour.between(first_hour, last_hour)))
                stats.update(equity_points=points, observed_hours=last_hour - first_hour + 1)
        if driver:
            market, private = await driver.finish(settle=profile in LADDER)
        else:
            market = market_stats(subscriptions, end)

    active = sum(bool(p.effects) for p in people)
    require(all(s.sequence == len(s.owner.effects) + 1 and s.deltas > 0 for s in private),
            "private subscriptions did not converge")
    runtime = state.exchange_runtime
    if readers:
        stats["online"] = authenticated_users(people[:profile.online])
        stats["receipt_reads"] = workload.receipt_reads
    mixed = None
    if private:
        # Capture what was verified at traffic stop and the time needed by
        # the real scheduler to finish. Never run a manual sweep for the gate.
        initial = at_stop if readers else None
        while True:
            async with state.db.session_factory() as db:
                checks = await db.scalar(text(CHECKED))
                errors = await db.scalar(text("SELECT coalesce(sum(failed),0)::bigint FROM exchange_work.audit_totals"))
            if initial is None:
                initial = checks
            if errors or checks == profile.enrolled or perf_counter() - end >= 60:
                break
            await asyncio.sleep(.5)
        mixed = dict(private_streams=len(private), owners=len({s.owner.uid for s in private}),
                     deltas=sum(s.deltas for s in private), private_frames=sum(s.frames for s in private),
                     scheduler=runtime.leader, accounting_runs=runtime.cycles["accounting"].runs,
                     retention_runs=runtime.cycles["queue_retention"].runs,
                     skipped_runs={k: v.skipped for k, v in runtime.cycles.items()},
                     cycle_health={k: dict(runs=v.runs, failures=v.failures, overruns=v.overruns,
                                           max_duration_ms=v.max_duration_ms, max_start_gap_ms=v.max_start_gap_ms)
                                   for k, v in runtime.cycles.items()},
                     job_failures=sum(v.failures for v in runtime.cycles.values()),
                     verified_at_stop=initial, drain_ms=round((perf_counter() - end) * 1000),
                     reconciled=checks, failures=errors, seeded_unread=10000)

    return dict(cluster=stats, mixed=mixed, arrivals=arrival_report, resources=resources,
                duration_seconds=round(seconds, 3), active=active, process_cpu_seconds=round(cpu_seconds, 2),
                late_rounds=late, process=dict(monitor.process(), half_bursts=monitor.half_bursts),
                http=dict(workload.stats(seconds), peak_server_order_requests=monitor.peak_orders,
                          server_place=distribution(monitor.placement_ms), round_peaks=peaks,
                          deferred_batches=retries.yielded - yielded, parallel_batches=retries.parallel - parallel,
                          retry_batches=retries.batches - batches, confirmed_retries=retries.recovered - recovered,
                          phases=monitor.order_phases(), followup=monitor.samples(FOLLOWUP_PHASES)),
                sql=monitor.stats(), market=market)


LATENCY_GOALS = {"p50_ms": 200, "p95_ms": 500, "p99_ms": 1000}


def _has_count(sample, expected):
    return isinstance(sample, dict) and type(sample.get("count")) is int and sample["count"] == expected


def _percentiles(sample, label, *, phase=False):
    # Sub-millisecond phases such as risk checks can round to 0.00 ms.
    # Missing, inverted or nonnumeric measurements must never count as fast.
    require(isinstance(sample, dict), f"invalid {label}")
    values = [sample.get(key) for key in LATENCY_GOALS]
    require(all(type(x) in (int, float) and isfinite(x) and (x >= 0 if phase else x > 0) for x in values)
            and values == sorted(values), f"invalid {label}")
    return dict(zip(LATENCY_GOALS, values, strict=True))


def latency_review(http):
    observed = _percentiles(http["latency"]["place"], "order latency")
    met = {key: observed[key] <= target for key, target in LATENCY_GOALS.items()}
    return dict(target=LATENCY_GOALS, observed=observed, met=met, achieved=all(met.values()))


# Same-host Linux reference from the three independent V7.7 CI jobs.
# Do not mix short Windows bursts or standalone kernel samples into it.
REFERENCE_77 = {
    "soak": (497.63, 1421.34, None),
    "scale": (3973.67, 8192.39, 25),
    "endurance": (1623.47, 6182.05, 404),
}


# Independent Ubuntu runs on V7.9 c16d0d9. Report each workflow and
# percentile separately. Do not add stage percentiles to estimate HTTP time.
REFERENCE_79 = {
    "soak": dict(place=(496.65, 855.38, 930.19), cancel=(773.12, 1130.83, 1216.40),
                 portfolio=(802.44, 1135.19, 1215.48)),
    "scale": dict(place=(955.35, 1518.00, 1599.98), cancel=(1226.04, 1707.94, 1797.34),
                  portfolio=(1255.14, 1777.06, 2166.25)),
    "endurance": dict(place=(1396.68, 2706.76, 3009.98), cancel=(2170.52, 3470.50, 3922.49),
                      portfolio=(2450.67, 3628.81, 4124.19)),
}


# Linux CI 52333133795, V8.1. Keep operations and scenarios distinct.
REFERENCE_81 = {
    "soak": {
        "cancel": (192.82, 399.69, 501.45),
        "lookup": (188.04, 463.69, 510.81),
        "place": (315.96, 548.52, 596.33),
        "portfolio": (189.81, 403.08, 473.29),
        "replay": (210.10, 417.12, 502.66),
    },
    "scale": {
        "cancel": (963.12, 1385.54, 1450.46),
        "lookup": (259.28, 947.89, 1041.79),
        "place": (1151.53, 2006.15, 2113.76),
        "portfolio": (922.58, 1317.73, 1477.94),
        "replay": (1483.96, 1836.55, 1985.67),
    },
    "endurance": {
        "cancel": (877.07, 1557.17, 1792.05),
        "lookup": (150.07, 952.13, 1205.73),
        "place": (842.19, 1660.49, 1868.31),
        "portfolio": (916.58, 1583.36, 1804.93),
        "replay": (1203.70, 1950.27, 2482.07),
    },
}

# Linux CI 52441817191 on the V8.3 tree merged as 767d36b. Each tuple
# is P50, P95, P99 in ms from that specific profile's completed run.
REFERENCE_83 = {
    "soak": {
        "cancel": (206.43, 347.69, 408.75),
        "lookup": (133.75, 358.25, 373.52),
        "place": (237.57, 400.29, 427.67),
        "portfolio": (227.96, 364.43, 401.39),
        "replay": (208.05, 411.37, 432.79),
    },
    "scale": {
        "cancel": (508.41, 767.43, 839.23),
        "lookup": (42.31, 125.22, 219.49),
        "place": (502.04, 1065.01, 1224.91),
        "portfolio": (521.75, 800.64, 871.39),
        "replay": (378.89, 703.21, 764.00),
    },
    "endurance": {
        "cancel": (1273.21, 1812.86, 2098.55),
        "lookup": (63.08, 120.06, 162.39),
        "place": (697.96, 1400.13, 1539.24),
        "portfolio": (1371.32, 1977.49, 2201.12),
        "replay": (401.69, 1278.66, 1858.76),
    },
}

# These are measured queue durations. Never infer queueing time by
# subtracting two independent percentiles from HTTP or ASGI observations.
ADMISSION_83 = {
    "soak": {
        "order.admission": (151.29, 317.02, 341.53),
        "cancel.admission": (126.43, 259.12, 325.76),
        "portfolio.admission": (137.65, 264.58, 300.11),
    },
    "scale": {
        "order.admission": (360.19, 853.23, 981.83),
        "cancel.admission": (393.83, 645.33, 712.82),
        "portfolio.admission": (405.44, 669.10, 730.98),
    },
    "endurance": {
        "order.admission": (471.59, 1126.07, 1226.76),
        "cancel.admission": (1009.58, 1514.40, 1778.58),
        "portfolio.admission": (1083.75, 1619.88, 1843.77),
    },
}

# The 10k-wallet regression predates V8.1. Passing the V8.1 comparison
# alone does not mean we have recovered the V7.9 tail.
SCALE_TARGETS = dict(place=1518.00, replay=1477.35, lookup=411.33)
ENDURANCE_TARGETS = {name: REFERENCE_81["endurance"][name][1] for name in ("cancel", "portfolio")}


def _tail_review(http, targets, label):
    observed = {op: _percentiles(http["latency"][op], label)["p95_ms"] for op in targets}
    met = {op: observed[op] <= target for op, target in targets.items()}
    return dict(target_p95_ms=targets, observed_p95_ms=observed, met=met, achieved=all(met.values()))


def scale_review(http):
    return _tail_review(http, SCALE_TARGETS, "burst observations")


def endurance_review(http):
    return _tail_review(http, ENDURANCE_TARGETS, "endurance observations")


def _compare(reference, samples, *, phase=False):
    comparison = {}
    for name, baseline in reference.items():
        values = _percentiles(samples.get(name), name, phase=phase)
        row = {}
        for key, before in zip(LATENCY_GOALS, baseline, strict=True):
            after = values[key]
            row[key] = dict(before=before, after=after, change_pct=round((after / before - 1) * 100, 2))
        comparison[name] = row
    return comparison


def latency_comparison(profile, http, reference=REFERENCE_79):
    return _compare(reference[profile], http["latency"])


# Same synthetic workflows, independent of runner speed. Allow individual
# misses, login touches and hourly observations, but not systematic fallback.
MEAN_SQL_LIMITS = {"place": 6, "cancel": 4, "portfolio": 4}


def validate_operations(http, sql, expected):
    stages = http.get("followup", {})
    require(set(stages) == set(FOLLOWUP_PHASES) and all(
        _has_count(value, expected[name.split(".")[0]])
        for name, value in stages.items()
    ), "missing cancellation or portfolio samples")
    for name, stage in stages.items():
        _percentiles(stage, name, phase=True)
    totals = sql.get("per_request", {})
    require(set(totals) == {"place", "cancel", "portfolio"}, "missing per-request SQL counts")
    for name, stats in totals.items():
        n = expected[name]
        require(stats.get("count") == n and all(type(stats.get(k)) is int for k in ("total", "maximum"))
                and n - 1 + stats["maximum"] <= stats["total"] <= n * stats["maximum"],
                "invalid per-request SQL counts")
        if expected["place"] >= 100:
            require(stats["total"] <= n * MEAN_SQL_LIMITS[name], f"{name} SQL budget exceeded: {stats}")
    for name in expected:
        _percentiles(http["latency"][name], "operation latency")
    require(sum(row["total"] for row in totals.values()) <= sql["statements"], "SQL attribution exceeds observations")


def contention(profile, report):
    http = report["http"]
    queue = http["phases"]["order.admission"]["p95_ms"]
    replay = http["latency"]["replay"]["p95_ms"]
    require(all(isfinite(v) and v > 0 for v in (queue, replay)), "missing contention samples")
    ref_queue, ref_retry, ref_skips = REFERENCE_77[profile]
    values = dict(admission_p95_ms=queue, replay_p95_ms=replay)
    reference = dict(admission_p95_ms=ref_queue, replay_p95_ms=ref_retry)
    if ref_skips is not None:
        values["skipped"] = sum(report["mixed"]["skipped_runs"].values())
        reference["skipped"] = ref_skips
    return dict(reference=reference, observed=values, improved={k: v < reference[k] for k, v in values.items()})


def validate_reads(http, count):
    # Every trade in these drills immediately retries exactly once. A
    # competing writer can legitimately require the full settlement path.
    reads, confirmed = http.get("retry_batches", 0), http.get("confirmed_retries", 0)
    deferred = http.get("deferred_batches")
    parallel = http.get("parallel_batches")
    require(type(reads) is int and type(confirmed) is int and 0 < reads <= count
            and type(deferred) is int and 0 <= deferred <= reads
            and type(parallel) is int and 0 <= parallel <= reads - deferred
            and 0 < confirmed <= min(64 * reads, count), "invalid retry batch counts")


def validate_cycles(mixed):
    health, skipped = mixed.get("cycle_health", {}), mixed.get("skipped_runs", {})
    require({"settlement", "accounting", "queue_retention", "webhooks", "supervision"} <= health.keys() == skipped.keys(),
            "missing scheduler observations")
    for name, row in health.items():
        metrics = ("failures", "runs", "overruns", "max_duration_ms", "max_start_gap_ms")
        require(type(skipped[name]) is int and skipped[name] >= 0
                and all(type(row.get(field)) is int and row[field] >= 0 for field in metrics)
                and row["failures"] == 0 and row["runs"] > 0 and row["overruns"] <= row["runs"]
                and (row["runs"] == 1 or row["max_start_gap_ms"] > 0),
                f"invalid scheduler observations for {name}")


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
    peaks, server = http["round_peaks"], http["server_place"]
    if profile.paced:
        validate_arrival(profile, report["arrivals"])
        for name in ("scheduled_to_complete", "launch_delay"):
            _percentiles(report["arrivals"][name], name, phase=name == "launch_delay")
        require(not peaks and 0 < http["peak_server_order_requests"] <= http["peak_clients"] <= profile.active,
                "invalid fixed-rate concurrency")
    else:
        require(http["peak_clients"] == profile.active and http["peak_server_order_requests"] == profile.active,
                f"order concurrency missed: client={http['peak_clients']} server={http['peak_server_order_requests']}")
        require(len(peaks) == profile.rounds and all(type(n) is int and 0 < n <= profile.active for n in peaks)
                and max(peaks) == http["peak_server_order_requests"], "invalid server order peaks")
    require(_has_count(server, count), "invalid server placement count")
    _percentiles(server, "server placement times")
    if profile.replicas:
        validate_cluster(profile, report)
    if profile == PROFILES["soak"] or profile.private:
        require(report["late_rounds"] == 0 and report["duration_seconds"] < seconds + profile.period_seconds,
                "scheduled cadence missed")
    expected = dict(place=count, replay=count, lookup=count, cancel=count // 2, portfolio=count)
    require(type(http.get("requests")) is int and http["requests"] == sum(expected.values())
            and type(http["errors"]) is int and http["errors"] == 0 and http["latency"].keys() == expected.keys()
            and all(_has_count(http["latency"][op], n) for op, n in expected.items()),
            "incomplete HTTP workload")
    require(same(ledger, dict(wallets=profile.enrolled, command_effects=count + count // 2,
                              duplicates=0, differences=0)), "inconsistent ledger")
    # Budget per complete place/replay/lookup/(cancel)/portfolio workflow,
    # including session touches and hourly observations at period boundaries.
    phases = http["phases"]
    require(set(phases) == set(ORDER_PHASES) and all(_has_count(x, count) for x in phases.values()),
            "missing first-placement phase observations")
    for name, stage in phases.items():
        _percentiles(stage, name, phase=True)
    validate_operations(http, report["sql"], expected)
    # Validate historical budgets before the independent acceptance decision.
    # Reject genuine regressions against the pre-optimization 30-minute reference.
    if profile == PROFILES["soak"]:
        observed = http["latency"]["place"]
        require(observed["p95_ms"] <= 1308.22 and observed["p99_ms"] <= 2057.61,
                f"order latency regression: {observed}, phases={phases}, sql={report['sql']}")
    validate_reads(http, count)
    budget = 28 * count
    if profile.private:
        m = report["mixed"]
        validate_cycles(m)
        require(m["scheduler"] and m["accounting_runs"] >= 2 and m["retention_runs"] >= 1
                and m["job_failures"] == 0 and m["failures"] == 0
                and m["reconciled"] == profile.enrolled and 0 <= m["drain_ms"] <= 60000,
                f"missing background reconciliation: {m}")
        require(m["private_streams"] == profile.private + profile.extra_tabs and m["owners"] == profile.private
                and m["deltas"] >= m["private_streams"] and m["seeded_unread"] == 10000,
                "missing authenticated users or delta updates")
        # Reserve a bounded reconciliation cost per changed wallet, a fixed
        # scheduler allowance per second and a read allowance per private frame.
        # Only the primary is instrumented by the SQLAlchemy listeners.
        budget += 20 * seconds
        if not profile.replicas:
            budget += 45 * (profile.enrolled + count) + 6 * m["private_frames"]
            require(report["sql"]["inbox_queries"] < m["private_frames"], "missing inbox reuse")
        require(report["sql"]["wallet_lock_queries"], "missing wallet measurements")
    require(0 < report["sql"]["statements"] <= budget, "SQL budget exceeded")


async def run(url, profile):
    async with paper_app(url, lifespan=bool(profile.private), external_worker=bool(profile.replicas)) as app:
        state = app.state
        require(state.exchange_tape.name == VENUE and not state.public_quotes, "expected synthetic tape")
        epoch = perf_counter()
        state.exchange_clock = lambda: TICK + int(perf_counter() - epoch)
        monitor = Monitor(app)
        # Start the worker tier at service startup so new wallets enter the
        # live queue immediately, including during session establishment.
        pool = consumers_pool(state, profile.consumers, epoch) if profile.replicas else nullcontext()
        async with loopback(monitor) as client, pool as consumers:
            people = await seed(state, client, profile.enrolled, profile.online or profile.active)
            if profile.private:
                async with state.db.session_factory.begin() as db:
                    await db.execute(text("""
                        INSERT INTO exchange_messages(user_id,kind,category,occurred_at,detail)
                        SELECT :uid, 'LIQUIDATION_RISK', 'risk', :ts, '{}' FROM generate_series(1,10000)
                    """), {"uid": people[0].uid, "ts": TICK})
                require((await state.exchange_feed.account(people[0].uid, TICK))["inbox"]["unread"] == 10000,
                        "incomplete unread workload")
            if profile.replicas:
                async with cluster(state, profile, epoch, consumers) as (readers, stats, ports):
                    slots = state.workspace_limits.placements.total_tokens
                    report = await exercise(state, client, profile, monitor, people, readers, stats, ports, epoch)
            else:
                slots = state.workspace_limits.placements.total_tokens
                report = await exercise(state, client, profile, monitor, people)
        report["ledger"] = await audit(state, people)
        report["environment"] = dict(system=platform.system(), python=platform.python_version(), cpu=cpu_context(),
                                     event_loop=type(asyncio.get_running_loop()).__module__,
                                     postgres=IMAGE, pool_size=state.settings.db_pool_size,
                                     max_overflow=state.settings.db_max_overflow,
                                     placement_slots=slots,
                                     public_encoding="gzip", private_encoding="market-gzip" if profile.private else None)
        return report


def acceptance(profile_name, payload):
    """Called only after integrity, sampling and historical budget validation."""
    profile = PROFILES[profile_name]
    if profile.paced:
        return dict(correctness=True, passed=True, failures=[], goal="fixed_rate",
                    scheduled=payload["arrivals"]["scheduled"], completed=payload["arrivals"]["completed"])
    peaks = payload["http"]["round_peaks"]
    reached = sum(peak == profile.active for peak in peaks)
    # Require full overlap in at least 95% of scheduled rounds, rounded up.
    # A single peak cannot certify a long run. All three scale rounds count.
    required = profile.rounds - profile.rounds // 20
    reasons = [] if reached >= required else ["concurrency_coverage"]
    goals = {"soak": "first_order_goal", "burst": "first_order_goal",
             "scale": "scale_recovery", "endurance": "endurance_recovery"}
    goal = goals.get(profile_name)
    if goal and payload.get(goal, {}).get("achieved") is not True:
        reasons.append(goal)
    return dict(correctness=True, passed=not reasons, failures=reasons, goal=goal,
                achieved_rounds=reached, required_rounds=required, total_rounds=profile.rounds)


def publish(profile_name, revision, result, path):
    """Preserve a completed but rejected measurement, never a false pass."""
    profile = PROFILES[profile_name]
    payload = dict(profile=profile_name, target=asdict(profile), revision=revision,
                   scope="offline", source=VENUE, batch=batch_id(), **result)
    try:
        validate(profile, result)
        if profile_name in ("soak", "burst"):
            payload["first_order_goal"] = latency_review(result["http"])
        if profile_name in REFERENCE_77:
            review = payload["contention"] = contention(profile_name, result)
            if result["environment"]["system"] == "Linux":
                http = result["http"]
                payload["latency_vs_79"] = latency_comparison(profile_name, http)
                payload["latency_vs_81"] = latency_comparison(profile_name, http, REFERENCE_81)
                payload["latency_vs_83"] = latency_comparison(profile_name, http, REFERENCE_83)
                payload["admission_vs_83"] = _compare(
                    ADMISSION_83[profile_name], http["phases"] | http["followup"], phase=True)
                require(review["improved"]["replay_p95_ms"], f"replay regression: {review}")
            if profile_name == "scale":
                payload["scale_recovery"] = scale_review(result["http"])
            elif profile_name == "endurance":
                payload["endurance_recovery"] = endurance_review(result["http"])
        gate = payload["acceptance"] = acceptance(profile_name, payload)
    except RuntimeError:
        if path:
            path.write_text(json.dumps(dict(payload, status="failed"), indent=2) + "\n", encoding="utf-8")
        raise
    return _publish(payload, gate, path)


def _publish(payload, gate, path):
    encoded = json.dumps(dict(payload, status="passed" if gate["passed"] else "held"),
                         indent=2, sort_keys=True, allow_nan=False)
    if path:
        path.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return gate


def verify_ladder(payload, revision, batch=None):
    """Recompute the complete offline decision before consuming an exported report."""
    if batch is None:
        batch = batch_id()
    try:
        require(isinstance(revision, str) and re.fullmatch("[a-f0-9]{40}", revision)
                and isinstance(batch, str) and batch and payload["batch"] == batch and payload["revision"] == revision
                and payload["profile"] == "ladder" and payload["scope"] == "offline"
                and payload["source"] == VENUE and payload["status"] == "passed", "unbound rate ladder")
        require(all(s["batch"] == batch and s["revision"] == revision for s in payload["stages"]),
                "mixed rate ladder inputs")
        gate = review_ladder(LADDER, payload["stages"], validate)
        require(gate["passed"] and same(gate, payload["acceptance"]),
                "rate ladder decision mismatch")
        return gate
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError("invalid rate ladder report") from exc


def _trial(profile, revision):
    # Do not reuse a database, scheduler, connection pool or driver between rates.
    with isolated(VENUE) as (_, url):
        result = venue_loop.run_server(run(url, profile))
    if revision:
        require(checkout_revision() == revision, "checkout changed during run")
    return result


def run_ladder(revision, path):
    payload = dict(profile="ladder", scope="offline", source=VENUE, revision=revision, batch=batch_id(), stages=[])
    try:
        for target in LADDER:
            stage = dict(target=asdict(target), revision=revision, batch=payload["batch"], **_trial(target, revision))
            payload["stages"].append(stage)
            if path:
                path.write_text(json.dumps(dict(payload, status="incomplete")) + "\n", encoding="utf-8")
        gate = payload["acceptance"] = review_ladder(LADDER, payload["stages"], validate)
    except Exception:
        if path:
            path.write_text(json.dumps(dict(payload, status="failed"), indent=2) + "\n", encoding="utf-8")
        raise
    return _publish(payload, gate, path)


def configure(profile):
    os.environ.update(FD_EXCHANGE_PLAN_DIGEST="", FD_EXCHANGE_PEAK_SECONDS="", FD_EXCHANGE_TARGET="", FD_EXCHANGE_RELEASE="",
                      FD_EXCHANGE_WORKSPACE_ID="", FD_VENUE_EVIDENCE_FILE="", FD_VENUE_EXECUTION="0", FD_EXCHANGE_VAULT="", FD_VENUE_ACCOUNTS_FILE="",
                      FD_SANDBOX_BINANCE_ENABLED="0", FD_SANDBOX_OKX_ENABLED="0",
                      FD_SANDBOX_OKX_OWNER="", FD_SANDBOX_BINANCE_STREAM="0", FD_SANDBOX_OKX_STREAM="0",
                      JWT_SECRET=secrets.token_hex(32), JWT_EXPIRY_MINUTES="120" if not profile or profile.replicas else "60")
    from fd_paper_trading.config import get_settings

    get_settings.cache_clear()
    pin_local_docker()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=[*PROFILES, "ladder"], default="smoke")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    profile = PROFILES.get(args.profile)
    if args.report:
        # Invalidate any previous result even if startup fails or the run is interrupted.
        args.report.write_text(json.dumps(dict(profile=args.profile, status="incomplete")) + "\n", encoding="utf-8")
    configure(profile)
    formal = args.profile in ("soak", "endurance", "sustained") or os.environ.get("GITHUB_ACTIONS") or batch_id()
    revision = checkout_revision() if formal else None
    if args.profile == "ladder":
        gate = run_ladder(revision, args.report)
    else:
        gate = publish(args.profile, revision, _trial(profile, revision), args.report)
    if not gate["passed"]:
        raise SystemExit("Capacity held: " + ", ".join(gate["failures"]))


if __name__ == "__main__":
    main()
