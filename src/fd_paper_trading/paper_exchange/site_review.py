"""Validate target observations and operator decisions without exposing private evidence."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .health_codes import ALERTS, LAG

VERSION = "7.5"
TTL = 30 * 86400
MIN_DURATION = 86400
MAX_GAP = 15
Counter = Annotated[int, Field(ge=0, le=10**12)]
Reference = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]


class Evidence(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)


class Summary(Evidence):
    duration_seconds: Counter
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
    peak_due: Counter
    peak_unqueued: Counter
    max_overdue_seconds: Counter


class Observation(Evidence):
    version: str
    scope: Literal["observation"]
    source: str
    target: str
    workspace_id: str
    release: str
    started_at: Counter
    at: Counter
    ended: Literal["duration", "interrupted"]
    requested_seconds: Counter
    interval_seconds: Counter
    summary: Summary
    alert_samples: dict[str, Counter]
    transitions: list[dict]
    omitted: Counter


def soak(item, site):
    """Require the actual observation shape; the manual checkbox alone is insufficient."""
    try:
        record = Observation.model_validate(item.get("observation"))
    except ValidationError:
        return None
    if any(getattr(record, key) != site[key] for key in ("version", "source", "target", "release", "workspace_id")):
        return None
    m = record.summary
    if (not record.started_at < record.at <= item["at"]
            or abs(record.at - record.started_at - m.duration_seconds) > 2
            or not 1 <= record.interval_seconds <= 60
            or not 1 <= record.requested_seconds <= TTL
            or not 2 <= m.samples <= 2 + m.duration_seconds // record.interval_seconds
            or (m.samples - 1) * m.max_gap_seconds < m.duration_seconds
            or m.duration_seconds > record.requested_seconds + m.max_gap_seconds
            or m.leader_changes >= m.samples or m.identity_changes >= m.samples
            or m.errors > m.samples or any(count > m.errors for count in record.alert_samples.values())
            or m.verified_samples > m.samples or m.peak_unqueued > m.peak_due
            or set(record.alert_samples) != set(ALERTS)
            or m.failed_checks > m.processed_checks):
        return None
    passed = (record.ended == "duration" and record.requested_seconds >= MIN_DURATION
              and m.duration_seconds >= record.requested_seconds and m.oldest_seconds <= LAG
              and max(m.max_gap_seconds, record.interval_seconds) <= MAX_GAP
              and m.max_overdue_seconds <= LAG and m.verified_samples == m.samples and not m.identity_changes
              and not (m.errors or m.failed_checks or record.omitted or record.transitions
                       or any(record.alert_samples.values())))
    return passed, m.model_dump(), record.at


class Incident(Evidence):
    check: str
    reference: Reference
    at: Counter
    disposition: Literal["open", "reconciled", "rolled_back", "recovered"]
    resolved_at: Counter | None = None


class Review(Evidence):
    reference: Reference
    at: Counter
    disposition: Literal["approved", "hold"]


_incidents = TypeAdapter(list[Incident])


def review(site, checks, now):
    """A closed incident requires a fresh check and a subsequent operator decision."""
    blocked = [row["id"] for row in checks if row["status"] != "passed"]
    measured = {row["id"]: row.get("measured_at", 0) for row in checks}
    # Retesting a continuous observation requires a full new interval after resolution.
    retested = measured.copy()
    for row in checks:
        if row.get("started_at"):
            retested[row["id"]] = row["started_at"]
    events = []
    try:
        incidents = _incidents.validate_python(site.get("incidents"), strict=True)
        for event in incidents:
            if (event.check not in measured or not 0 < event.at <= now
                    or (event.disposition == "open") != (event.resolved_at is None)
                    or event.resolved_at is not None and not event.at <= event.resolved_at <= now):
                raise ValueError
            events.append(event.model_dump(exclude={"reference"}))
            if event.resolved_at is None:
                blocked.append("open_incident")
            elif retested[event.check] <= event.resolved_at:
                blocked.append("retest")
    except ValueError:
        blocked.append("incident_log")
        events.clear()
    decision = "pending"
    reviewed_at = None
    try:
        record = Review.model_validate(site.get("review"))
        if not 0 <= now - record.at < TTL or record.at < max(measured.values()):
            blocked.append("review")
        else:
            decision, reviewed_at = record.disposition, record.at
            if decision != "approved":
                blocked.append("hold")
    except ValidationError:
        blocked.append("review")
    return dict(complete=not blocked, blockers=list(dict.fromkeys(blocked)), incidents=events,
                decision=decision, reviewed_at=reviewed_at)
