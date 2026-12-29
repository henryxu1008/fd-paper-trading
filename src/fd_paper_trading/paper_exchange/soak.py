"""Bounded deployment observations. No traffic generation or acceptance decision."""
import asyncio
import json
import math
import time

from . import observer
from .health_codes import ALERTS
from .site_review import VERSION


class Samples:
    """Keep only aggregate counters and bounded transitions, never raw samples."""

    def __init__(self, target, release):
        self.identity = target, release
        self.summary = dict(duration_seconds=0, samples=0, max_gap_seconds=0, errors=0,
                            peak_depth=0, oldest_seconds=0, processed_checks=0, failed_checks=0,
                            peak_due=0, peak_unqueued=0, max_overdue_seconds=0,
                            leader_changes=0, verified_samples=0, identity_changes=0,
                            min_workers=0, max_workers=0)
        self.counts = dict.fromkeys(ALERTS, 0)
        self.changes = []
        self.omitted = 0
        self._alerts = ()
        self._leader = None
        self._identity = None
        self._checks = None
        self._last = None

    def record(self, view, elapsed, wall):
        out = self.summary
        alerts = set(view["alerts"])
        if self._last is not None:
            previous, stamp = self._last
            gap = elapsed - previous
            # Some monotonic clocks pause during suspend. Count an observation
            # gap even there, and never credit wall clock jumps as soak time.
            if abs(wall - stamp - gap) > 2:
                alerts.add("clock")
            out["max_gap_seconds"] = max(out["max_gap_seconds"], math.ceil(max(gap, wall - stamp)))
        self._last = elapsed, wall
        out["samples"] += 1
        out["duration_seconds"] = int(elapsed)
        if "database" not in alerts:
            out["peak_depth"] = max(out["peak_depth"], view["depth"])
            out["oldest_seconds"] = max(out["oldest_seconds"], view["oldest"])
            out["peak_due"] = max(out["peak_due"], view["due"])
            out["peak_unqueued"] = max(out["peak_unqueued"], view["unqueued"])
            out["max_overdue_seconds"] = max(out["max_overdue_seconds"], view["overdue"])
            workers = view.get("workers", 0)
            out["min_workers"] = workers if out["samples"] == 1 else min(workers, out["min_workers"])
            out["max_workers"] = max(workers, out["max_workers"])
            identity = view.get("target"), view.get("release")
            if not all(identity) or view["leader"] is None or not workers:
                alerts.add("identity_missing")
            else:
                if self._identity is not None and self._identity != identity:
                    out["identity_changes"] += 1
                self._identity = identity
                if identity == self.identity and view.get("unverified_workers") == 0:
                    out["verified_samples"] += 1
                else:
                    alerts.add("identity_mismatch")
            if view["leader"] is not None:
                if self._leader is not None and self._leader != view["leader"]:
                    out["leader_changes"] += 1
                self._leader = view["leader"]
            # These are cumulative *attempts*, including failures. A failure
            # and retry can both occur between two apparently healthy polls.
            checks = view["processed"], view["failed"]
            if self._checks is not None:
                processed = checks[0] - self._checks[0]
                failed = checks[1] - self._checks[1]
                if not 0 <= failed <= processed:
                    alerts.add("counter_reset")
                else:
                    out["processed_checks"] += processed
                    out["failed_checks"] += failed
                    if failed:
                        alerts.add("check_failed")
            self._checks = checks
        if alerts:
            out["errors"] += 1
        # Never copy a diagnostic string or a lock holder ID to the report.
        current = tuple(key for key in self.counts if key in alerts)
        for key in current:
            self.counts[key] += 1
        if current != self._alerts:
            if len(self.changes) < 64:
                self.changes.append(dict(elapsed_seconds=int(elapsed), alerts=current))
            else:
                self.omitted += 1
            self._alerts = current


async def observe(database, source, *, target, release, path, duration, interval):
    """An observation spans completed samples. Never invent missed polls."""
    loop = asyncio.get_running_loop()
    samples = Samples(target, release)
    with path.open("x", encoding="utf-8") as stream:
        start = workspace = None
        started_at = int(time.time())
        ended = "interrupted"

        def save(status):
            stream.seek(0)
            json.dump(dict(scope="observation", version=VERSION, source=source, target=target, release=release,
                           workspace_id=workspace, started_at=started_at, at=int(time.time()), ended=status,
                           requested_seconds=duration, interval_seconds=interval, summary=samples.summary,
                           alert_samples=samples.counts, transitions=samples.changes, omitted=samples.omitted),
                      stream, indent=2)
            stream.truncate()
            stream.flush()

        checkpoint = 0
        try:
            while True:
                view = await observer.poll(database, source, include_leader=True)
                if not workspace:
                    workspace = view.get("workspace_id")
                if not workspace or workspace != view.get("workspace_id"):
                    view = dict(view, alerts=[*view["alerts"], "identity_mismatch"])
                now = loop.time()
                wall = time.time()
                if start is None:
                    start = now
                    started_at = int(wall)
                elapsed = now - start
                samples.record(view, elapsed, wall)
                if elapsed >= duration:
                    ended = "duration"
                    break
                # Leave aggregate progress after a process loss. A checkpoint is
                # deliberately ineligible for acceptance and never resumes a run.
                if elapsed >= checkpoint:
                    save("running")
                    checkpoint = elapsed + 60
                # Keep a fixed cadence without a burst of catch-up reads after a stall.
                due = min(duration, (math.floor(elapsed / interval) + 1) * interval)
                await asyncio.sleep(due - elapsed)
        finally:
            save(ended)
    print(json.dumps(dict(scope="observation", summary=samples.summary)))
    return 2 if samples.summary["errors"] else 0
