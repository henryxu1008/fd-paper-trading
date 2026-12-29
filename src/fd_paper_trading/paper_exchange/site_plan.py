"""Bind an operator's pre-test plan and final decision to their exact inputs."""
import hashlib
import json
import os
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


BUDGETS = {
    "peak": ("required_concurrency", "required_rps", "limit_ms"),
    "restore": ("rto_limit_ms", "gap_limit_seconds"),
    "failover": ("limit_ms",),
    "shutdown": ("limit_ms",),
    "rollback": ("limit_ms",),
}


class Plan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    approved_at: Annotated[int, Field(gt=0, le=10**12)]
    reference: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]
    peak_seconds: Annotated[int, Field(ge=30, le=3600)]
    workers: Annotated[int, Field(ge=1, le=10000)]
    previous_release: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


def pin():
    # Kept separately from the editable checklist, including on the sampling API.
    return os.getenv("FD_EXCHANGE_PLAN_DIGEST", "")


def _fingerprint(scope, data):
    payload = json.dumps([scope, data], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def plan_digest(site):
    plan = Plan.model_validate(site["plan"])
    if plan.previous_release == site["release"]:
        raise ValueError("Expected a distinct rollback build")
    identity = {key: site[key] for key in ("target", "workspace_id", "release", "source", "scope", "version")}
    budgets = {}
    for check, fields in BUDGETS.items():
        budgets[check] = {}
        for field in fields:
            value = site["checks"][check][field]
            minimum = {"gap_limit_seconds": 0, "required_concurrency": 2}.get(field, 1)
            if type(value) is not int or not minimum <= value <= 10**12:
                raise ValueError("Missing budget")
            budgets[check][field] = value
    return _fingerprint("plan", (identity, plan.model_dump(), budgets))


def matches(site, checks, now, ttl):
    try:
        if not pin() or pin() != plan_digest(site):
            return False
        plan = site["plan"]
        peak = site["checks"]["peak"]["observation"]
        cycle = site["checks"]["rollback"]["observation"]
        return (0 <= now - plan["approved_at"] < ttl
                and all(plan["approved_at"] < row["started_at"] for row in checks if "started_at" in row)
                and peak["seconds"] == plan["peak_seconds"]
                and cycle["snapshots"][0]["release"] == plan["previous_release"])
    except (ValueError, KeyError, IndexError, TypeError):
        return False


def stage_digest(parent, entry):
    """Any change to a prior measurement or its review invalidates later stages."""
    return _fingerprint("rollout-8.5", (parent, entry))


def review_digest(site):
    """Bind raw evidence, manual measurements, incidents and decision metadata."""
    review = dict(site["review"])
    review.pop("evidence_digest", None)
    return _fingerprint("review", dict(site, review=review))
