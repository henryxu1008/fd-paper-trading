"""Read-only, incremental verification after site acceptance. Never routes traffic."""
from typing import Literal

from pydantic import BaseModel, ConfigDict

from . import site_capacity, site_plan, site_review

STEPS = (10, 50, 100)


class Stage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    percent: int
    at: site_review.Counter
    reference: site_review.Reference
    decision: Literal["confirm", "hold", "rollback"]
    capacity: dict
    stability: dict
    digest: str


def _ceil_percent(n, percent):
    return (n * percent + 99) // 100


def _evaluate(stage, site, after):
    result = site_capacity.measurement(stage.capacity, site, stage.at)
    seconds = site["plan"]["peak_seconds"]
    health = site_review.observation_result(
        dict(at=stage.at, observation=stage.stability), site, minimum_seconds=max(60, seconds))
    if not result or not health:
        raise ValueError("Incomplete evidence")
    clean, actual, peak = result
    healthy, summary, end = health
    # A fresh stability run must bracket the whole load, including the drain.
    if (not after < stage.stability["started_at"] < peak.started_at < peak.at < end <= stage.at
            or peak.seconds != seconds or not peak.arrivals_by_third):
        raise ValueError("Invalid chronology or measurement window")
    plan = site["checks"]["peak"]
    rate = _ceil_percent(plan["required_rps"], stage.percent)
    overlap = _ceil_percent(plan["required_concurrency"], stage.percent)
    # Allow a request on the boundary to fall into the next third. The overall
    # measured rate includes time spent draining and gets no such allowance.
    reasons = []
    if not healthy or summary["leader_changes"]:
        reasons.append("stability")
    if not clean:
        reasons.append("requests")
    if actual["measured_rps"] < rate or min(peak.arrivals_by_third) < max(1, (rate * seconds) // 3 - 1):
        reasons.append("rate")
    if actual["concurrency"] < overlap:
        reasons.append("concurrency")
    if not actual["p95_ms"] or actual["p95_ms"] > plan["limit_ms"]:
        reasons.append("latency")
    return dict(percent=stage.percent, at=stage.at, required_rps=rate, measured_rps=actual["measured_rps"],
                concurrency=actual["concurrency"], required_concurrency=overlap,
                p95_ms=actual["p95_ms"], limit_ms=plan["limit_ms"], blockers=reasons)


def progress(stages, site, review, now):
    """Expose only fixed decisions and measured numbers, never private records."""
    status = dict(state="blocked", stages=[], next_percent=None)
    if not review["complete"]:
        return status
    try:
        previous = site["review"]["evidence_digest"]
        after = review["reviewed_at"]
        references = {site["review"]["reference"].strip().casefold()}
        if type(stages) is not list or len(stages) > len(STEPS):
            raise ValueError
        for expected, raw in zip(STEPS, stages):
            row = Stage.model_validate(raw)
            key = row.reference.strip().casefold()
            if (key in references or row.percent != expected or not after < row.at <= now
                    or row.digest != site_plan.stage_digest(previous, row.model_dump(exclude={"digest"}))):
                raise ValueError
            result = _evaluate(row, site, after)
            status["stages"].append(result)
            if row.decision != "confirm" or result["blockers"]:
                # Later successes cannot overwrite a failed stage.
                status["state"] = "rollback" if row.decision == "rollback" else "hold"
                return status
            references.add(key)
            after, previous = row.at, row.digest
        if len(stages) == len(STEPS):
            status["state"] = "complete"
        else:
            status.update(state="pending", next_percent=STEPS[len(stages)])
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        status["state"] = "invalid"
    return status
