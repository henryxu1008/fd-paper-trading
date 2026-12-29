"""Bounded, independently attributable intervals for the read-only deployment monitor."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

MAX_WINDOWS = 24
Counter = Annotated[int, Field(ge=0, le=10**12)]


class Counters(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    samples: Counter
    max_gap_seconds: Counter
    errors: Counter
    peak_depth: Counter
    oldest_seconds: Counter
    processed_checks: Counter
    failed_checks: Counter
    leader_changes: Counter
    verified_samples: Counter
    identity_changes: Counter
    min_workers: Counter
    max_workers: Counter
    peak_due: Counter
    peak_unqueued: Counter
    max_overdue_seconds: Counter


class Summary(Counters):
    duration_seconds: Counter


class Window(Counters):
    model_config = ConfigDict(extra="forbid")

    start_seconds: Counter
    end_seconds: Counter
    scheduled: Counter
    first_ms: Counter
    last_ms: Counter
    max_lag_ms: Counter


# Each check or transition belongs only to the sample at which it was observed.
# The previous reading survives a boundary so slow polls and failures straddling
# an hour are credited to the new window instead of disappearing.
_TOTALS = ("samples", "errors", "processed_checks", "failed_checks", "leader_changes",
           "verified_samples", "identity_changes")
_PEAKS = tuple(key for key in Counters.model_fields if key not in _TOTALS and key != "min_workers")


def schedule(duration, interval):
    """[0, end], then (start, end]. Always schedule one final partial interval."""
    hour = 3600
    width = max(1, (duration + MAX_WINDOWS * hour - 1) // (MAX_WINDOWS * hour)) * hour
    for start in range(0, max(duration, 1), width):
        end = min(start + width, duration)
        scheduled = end // interval - start // interval + int(start == 0)
        if end == duration and end % interval:
            scheduled += 1
        yield dict(start_seconds=start, end_seconds=end, scheduled=scheduled)


def aggregate(windows):
    """Recompute the public summary, never accepting a separate optimistic tally."""
    active = [w for w in windows if w["samples"]]
    if not active:
        return dict.fromkeys(Summary.model_fields, 0)
    return dict(duration_seconds=active[-1]["last_ms"] // 1000,
                min_workers=min(w["min_workers"] for w in active),
                **{k: sum(w[k] for w in active) for k in _TOTALS},
                **{k: max(w[k] for w in active) for k in _PEAKS})


def complete(duration, interval, windows, summary):
    """Validate exact cadence, both edges, inter-window gaps and aggregate consistency."""
    plan = list(schedule(duration, interval))
    if len(windows) != len(plan) or aggregate(windows) != summary:
        return False
    previous = 0
    for w, spec in zip(windows, plan, strict=True):
        if any(w[key] != value for key, value in spec.items()) or w["samples"] != spec["scheduled"]:
            return False
        start, end = spec["start_seconds"], spec["end_seconds"]
        first = min(duration, (start // interval + 1) * interval) if start else 0
        last = end if end == duration else end // interval * interval
        gap, lag = 1000 * w["max_gap_seconds"], w["max_lag_ms"]
        if (lag >= 1000 * interval or not 0 <= w["first_ms"] - 1000 * first <= lag
                or not 0 <= w["last_ms"] - 1000 * last <= lag
                or not 0 <= w["first_ms"] - previous <= gap
                or not 0 <= w["last_ms"] - w["first_ms"] <= (w["samples"] - 1) * gap
                or not start and w["first_ms"] != 0
                or w["samples"] != w["verified_samples"] or w["min_workers"] > w["max_workers"]
                or w["peak_unqueued"] > w["peak_due"] or w["failed_checks"] > w["processed_checks"]
                or w["leader_changes"] > w["samples"] - int(start == 0)):
            return False
        previous = w["last_ms"]
    return True
