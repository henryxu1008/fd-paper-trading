"""One explicitly enabled measurement of local order submissions, independent of the trace ring."""
import hashlib
import json
import os
import re
import time
from bisect import bisect_left
from contextlib import contextmanager
from math import ceil

from pydantic import ValidationError

from . import site_plan
from .site_review import VERSION, Counter, Evidence

# Inclusive millisecond upper bounds. The last counter records overflows.
# Fixed buckets bound work and memory regardless of throughput.
BOUNDS = (1, 2, 5, 10, 20, 30, 40, 50, 75, 100, 125, 150, 175, 200, 250, 300,
          400, 500, 750, 1000, 1500, 2000, 3000, 5000, 10000, 30000, 60000)


def binding(site):
    """The aggregate binds the deployment and the pre-approved plan at process startup."""
    values = [site[key] for key in ("target", "release", "workspace_id", "source")]
    if plan := site_plan.pin():
        values.append(plan)
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def p95(counts):
    rank = (95 * sum(counts) + 99) // 100
    if rank:
        for ms, count in zip(BOUNDS, counts):
            rank -= count
            if rank <= 0:
                return ms
    return None


class Window:
    """Updated synchronously by the single ASGI loop. A partial window is never exportable."""

    def __init__(self, seconds, deployment):
        self.seconds = seconds
        self.deployment = deployment
        self.start = self.started_at = self.last = None
        self.inflight = self.peak = self.errors = self.replays = 0
        self.counts = [0] * (len(BOUNDS) + 1)
        self.thirds = [0, 0, 0]
        self.clock_gap = self.finished = False

    @classmethod
    def configured(cls, source, identity):
        raw = os.getenv("FD_EXCHANGE_PEAK_SECONDS")
        if not raw:
            return None
        if site_plan.pin() and not re.fullmatch(r"[a-f0-9]{64}", site_plan.pin()):
            raise ValueError("Check the pre-approved plan digest")
        if not identity or not raw.isascii() or not raw.isdecimal() or not 30 <= int(raw) <= 3600:
            raise ValueError("Set the deployment identity and a 30–3600 second order measurement window")
        return cls(int(raw), binding(dict(identity, source=source)))

    @contextmanager
    def request(self):
        now = time.monotonic()
        if self.start is None:
            self.start, self.started_at = now, time.time()
        if now >= self.start + self.seconds:
            yield None
            return
        # Three equal arrival periods distinguish ongoing activity from a single early burst.
        self.thirds[min(2, int((now - self.start) * 3 / self.seconds))] += 1
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        receipt = {}
        try:
            yield receipt
        except BaseException:
            receipt.clear()
            raise
        finally:
            self.inflight -= 1
            self.last = time.monotonic()
            self._check_clock(self.last)
            self.counts[bisect_left(BOUNDS, ceil((self.last - now) * 1000))] += 1
            if receipt.get("sent") is not True or type(receipt.get("replayed")) is not bool:
                self.errors += 1
            elif receipt["replayed"]:
                self.replays += 1

    def _check_clock(self, now):
        if abs(time.time() - self.started_at - (now - self.start)) > 2:
            self.clock_gap = True

    def status(self):
        state = "waiting"
        if self.start is not None:
            now = time.monotonic()
            if not self.finished:
                self._check_clock(now)
                self.finished = not self.inflight and now >= self.start + self.seconds
            state = "finished" if self.finished else "measuring" if now < self.start + self.seconds else "draining"
        return dict(state=state, seconds=self.seconds, requests=sum(self.counts), inflight=self.inflight,
                    concurrency=self.peak, errors=self.errors, replays=self.replays, p95_ms=p95(self.counts))

    def observation(self):
        if self.status()["state"] != "finished":
            return None
        # Include time draining slow requests. A later export cannot extend or shorten the measured period.
        duration = max(self.seconds * 1000, ceil((self.last - self.start) * 1000))
        return dict(version=VERSION, scope="local_order_window", deployment=self.deployment,
                    started_at=int(self.started_at), at=int(self.started_at + duration / 1000),
                    seconds=self.seconds, duration_ms=duration, concurrency=self.peak,
                    counts=list(self.counts), arrivals_by_third=list(self.thirds), bounds_ms=list(BOUNDS), errors=self.errors,
                    replays=self.replays, clock_gap=self.clock_gap)


class Peak(Evidence):
    version: str
    scope: str
    deployment: str
    started_at: Counter
    at: Counter
    seconds: Counter
    duration_ms: Counter
    concurrency: Counter
    counts: list[Counter]
    bounds_ms: list[Counter]
    errors: Counter
    replays: Counter
    clock_gap: bool
    arrivals_by_third: list[Counter] | None = None


def measurement(observation, site, at):
    try:
        proof = Peak.model_validate(observation)
    except ValidationError:
        return None
    if (proof.version != VERSION or proof.scope != "local_order_window" or proof.deployment != binding(site)
            or not 30 <= proof.seconds <= 3600 or proof.bounds_ms != list(BOUNDS)
            or len(proof.counts) != len(BOUNDS) + 1 or not proof.started_at < proof.at <= at
            or abs(proof.at - proof.started_at - proof.duration_ms / 1000) > 1
            or proof.duration_ms < proof.seconds * 1000):
        return None
    requests = sum(proof.counts)
    actual = dict(concurrency=proof.concurrency, requests=requests, errors=proof.errors,
                  duration_ms=proof.duration_ms, p95_ms=p95(proof.counts))
    if proof.arrivals_by_third is not None and (
            len(proof.arrivals_by_third) != 3 or sum(proof.arrivals_by_third) != requests):
        return None
    if not 1 <= proof.concurrency <= requests or proof.errors + proof.replays > requests:
        return None
    valid = not (proof.replays or proof.clock_gap or proof.counts[-1] or proof.errors)
    actual.update(started_at=proof.started_at, replays=proof.replays, overflows=proof.counts[-1],
                  measured_rps=(requests - proof.errors - proof.replays) * 1000 // proof.duration_ms)
    return valid, actual, proof


def check_peak(item, site):
    result = measurement(item.get("observation"), site, item["at"])
    if not result:
        return None
    valid, actual, proof = result
    fields = ("concurrency", "requests", "errors", "duration_ms", "p95_ms")
    return valid and all(item.get(k) == actual[k] for k in fields), actual, proof.at
