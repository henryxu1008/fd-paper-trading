"""Open-loop load on the same synthetic cluster, with a separate HTTP driver."""
import asyncio
import multiprocessing
from contextlib import AsyncExitStack, asynccontextmanager
from time import perf_counter, process_time
from types import SimpleNamespace

import aiohttp

from capacity_streams import _response, _stop
from capacity_workload import Rejected, Workload, distribution, http_pool, require
from exchange_resilience import TICK
from fd_paper_trading import venue_loop
from fd_paper_trading.paper_exchange.tape import SYNTHETIC


async def schedule(workload, people, profile, start):
    """Use absolute deadlines. No completion can delay the next arrival."""
    rate = profile.active / profile.period_seconds
    planned = profile.active * profile.rounds
    counts = dict(scheduled=planned, started=0, completed=0, rejected=0, timeouts=0,
                  failed=0, dropped=0, peak_outstanding=0, pending_at_end=0)
    offsets, elapsed, busy = [], [], set()
    periods = [0] * profile.rounds

    async def place(i, slot, due):
        actual = perf_counter()
        offsets.append(max(0, 1000 * (actual - due)))
        counts["started"] += 1
        period = int((actual - start) / profile.period_seconds)
        if 0 <= period < len(periods):
            periods[period] += 1
        try:
            await workload.trade(people[slot], (slot + i // profile.active) % 2 == 0)
        except TimeoutError:
            counts["timeouts"] += 1
        except Rejected:
            counts["rejected"] += 1
        except (RuntimeError, aiohttp.ClientError):
            counts["failed"] += 1
        else:
            counts["completed"] += 1
            elapsed.append((perf_counter() - due) * 1000)
        finally:
            busy.remove(slot)

    async def until(due):
        while (remaining := due - perf_counter()) > 0:
            await asyncio.sleep(remaining)

    async with asyncio.TaskGroup() as group:
        for i in range(planned):
            due = start + i / rate
            await until(due)
            slot = i % profile.active
            # Never queue behind a slow client or silently reduce offered load.
            if slot in busy:
                counts["dropped"] += 1
                continue
            busy.add(slot)
            counts["peak_outstanding"] = max(counts["peak_outstanding"], len(busy))
            group.create_task(place(i, slot, due))
        end = start + planned / rate
        await until(end)
        counts["pending_at_end"] = len(busy)
    return dict(counts, target_per_second=rate, per_window=periods,
                launch_delay=distribution(offsets) if offsets else None,
                scheduled_to_complete=distribution(elapsed) if elapsed else None,
                drain_ms=round((perf_counter() - end) * 1000, 2))


async def _send(pipe, ports, epoch, people, profile):
    from fd_paper_trading.api.replica import HTTP_IDLE_SECONDS

    state = SimpleNamespace(exchange_clock=lambda: TICK + int(perf_counter() - epoch), exchange_tape=SYNTHETIC)
    async with AsyncExitStack() as stack:
        sessions = [await stack.enter_async_context(aiohttp.ClientSession(
            base_url=f"http://127.0.0.1:{port}", trust_env=False,
            connector=http_pool(HTTP_IDLE_SECONDS if index else venue_loop.HTTP_IDLE_SECONDS),
            timeout=aiohttp.ClientTimeout(total=15))) for index, port in enumerate(ports)]
        workload = Workload(sessions[0], state, sessions[1:])
        pipe.send("ready")
        start = await asyncio.to_thread(pipe.recv)
        cpu = process_time()
        report = await schedule(workload, people, profile, start)
        report["driver_cpu_seconds"] = round(process_time() - cpu, 3)
        # Headers never return to the parent or enter an artifact.
        pipe.send((report, dict(workload.samples), workload.peak, workload.receipt_reads,
                   [person.effects for person in people]))


def _driver(pipe):
    with pipe:
        venue_loop.run(_send(pipe, *pipe.recv()))


@asynccontextmanager
async def load_process(profile, people, ports, epoch):
    """Spawn away from the API loop. Exchange only ephemeral fixtures on a private pipe."""
    require(ports and all(type(port) is int and 0 < port < 65536 for port in ports), "invalid loopback ports")
    ctx = multiprocessing.get_context("spawn")
    pipe, child = ctx.Pipe()
    job = ctx.Process(target=_driver, args=(child,), daemon=True)
    job.start()
    child.close()
    finished = False
    try:
        async with asyncio.timeout(90):
            await asyncio.to_thread(pipe.send, (ports, epoch, people[:profile.active], profile))
            require(await _response(pipe) == "ready", "arrival driver did not start")

        async def run(start, workload):
            nonlocal finished
            pipe.send(start)
            async with asyncio.timeout(profile.period_seconds * profile.rounds + 90):
                result, samples, peak, reads, effects = await _response(pipe)
            for person, rows in zip(people[:profile.active], effects, strict=True):
                person.effects = rows
            workload.samples.update(samples)
            workload.peak, workload.receipt_reads = peak, reads
            finished = True
            return result
        yield run
    finally:
        await asyncio.to_thread(_stop, job, finished)
        pipe.close()


def validate_arrival(profile, sample):
    count = profile.active * profile.rounds
    counts = ("started", "completed", "scheduled", "rejected", "timeouts", "failed", "dropped",
              "pending_at_end", "peak_outstanding")
    require(all(type(sample.get(k)) is int for k in counts), "non-integer fixed-rate counts")
    require(sample["scheduled"] == sample["started"] == sample["completed"] == count and
            all(sample[key] == 0 for key in ("rejected", "timeouts", "failed", "dropped")),
            "incomplete fixed-rate orders")
    require(sample["target_per_second"] == profile.active / profile.period_seconds
            and len(sample["per_window"]) == profile.rounds and sum(sample["per_window"]) == count
            and all(type(n) is int and abs(n - profile.active) <= 1 for n in sample["per_window"]),
            "incomplete arrival windows")
    require(0 <= sample["pending_at_end"] <= sample["peak_outstanding"] <= profile.active
            and sample["peak_outstanding"] > 0 and 0 <= sample["drain_ms"] < 5000
            and sample["scheduled_to_complete"]["count"] == count
            and sample["launch_delay"]["count"] == count and sample["launch_delay"]["p99_ms"] <= 100,
            "incomplete arrival timings")
