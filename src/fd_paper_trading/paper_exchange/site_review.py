"""Validate target observations and operator decisions without exposing private evidence."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from . import site_plan
from .health_codes import ALERTS, LAG
from .observation_windows import MAX_WINDOWS, Counter, Summary, Window, complete

VERSION = "7.5"
TTL = 30 * 86400
MIN_DURATION = 86400
MAX_GAP = 15
Reference = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]
MANUAL = frozenset({"failover", "orders", "funds", "shutdown", "device"})


class Evidence(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)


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
    # Retain old observations for diagnosis, never for promotion.
    windows: list[Window] = Field(default_factory=list, max_length=MAX_WINDOWS)
    plan_digest: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")
    alert_samples: dict[str, Counter]
    transitions: list[dict]
    omitted: Counter


def soak(item, site):
    """Formal acceptance always requires a full day on the target."""
    return observation_result(item, site, minimum_seconds=MIN_DURATION)


def observation_result(item, site, *, minimum_seconds):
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
            or m.min_workers > m.max_workers or m.verified_samples > m.samples or m.peak_unqueued > m.peak_due
            or set(record.alert_samples) != set(ALERTS)
            or m.failed_checks > m.processed_checks):
        return None
    expected = site["plan"].get("workers") if isinstance(site.get("plan"), dict) else None
    windows = [window.model_dump() for window in record.windows]
    passed = (type(minimum_seconds) is int and minimum_seconds > 0
              and bool(record.plan_digest) and record.plan_digest == site_plan.pin()
              and complete(record.requested_seconds, record.interval_seconds, windows, m.model_dump())
              and type(expected) is int and m.min_workers == m.max_workers == expected > 0
              and record.ended == "duration" and record.requested_seconds >= minimum_seconds
              and m.duration_seconds >= record.requested_seconds and m.oldest_seconds <= LAG
              and max(m.max_gap_seconds, record.interval_seconds) <= MAX_GAP
              and m.max_overdue_seconds <= LAG and m.verified_samples == m.samples and not m.identity_changes
              and not (m.errors or m.failed_checks or record.omitted or record.transitions
                       or any(record.alert_samples.values())))
    return passed, m.model_dump(), record.at


class ManualRun(Evidence):
    batch_id: Reference
    reference: Reference
    started_at: Counter
    finished_at: Counter
    retest_of: list[Reference]


def manual_run(item, now):
    try:
        run = ManualRun.model_validate(item)
    except ValidationError:
        return None
    duration = item.get("duration_ms", 0)
    if (not 0 < run.started_at < run.finished_at <= item["at"] <= now
            or now - run.finished_at >= TTL or len(set(run.retest_of)) != len(run.retest_of)
            or type(duration) is not int or duration > (run.finished_at - run.started_at + 1) * 1000):
        return None
    return run


class Incident(Evidence):
    check: str
    reference: Reference
    at: Counter
    disposition: Literal["open", "reconciled", "rolled_back", "recovered"]
    resolved_at: Counter | None = None
    failed_batch_id: Reference | None = None
    failed_reference: Reference | None = None


class Review(Evidence):
    reference: Reference
    at: Counter
    disposition: Literal["approved", "hold"]
    evidence_digest: str = ""


_incidents = TypeAdapter(list[Incident])


def _manual_blockers(site, incidents):
    """Batch identifiers and original references stay in the private file."""
    records = site.get("checks", {})
    groups = {key: set() for key in MANUAL}
    failed_batches, failed_records = set(), set()
    for event in incidents:
        if event.check in MANUAL and event.resolved_at is not None:
            if not event.failed_batch_id or not event.failed_reference:
                yield "incident_log"
                continue
            failed_batches.add(event.failed_batch_id.strip().casefold())
            failed_records.add(event.failed_reference.strip().casefold())
            groups[event.check].add(event.reference)
    batches, originals = set(), set()
    # Even an incomplete emulator record must not be reused as physical evidence.
    for key in (*sorted(MANUAL), "emulator"):
        row = site.get("emulator") if key == "emulator" else records.get(key)
        if not isinstance(row, dict):
            continue
        for field, seen, failed in (("batch_id", batches, failed_batches), ("reference", originals, failed_records)):
            value = row.get(field)
            if isinstance(value, str) and (value := value.strip().casefold()):
                if value in seen:
                    yield "batch"
                if value in failed:
                    yield "retest"
                seen.add(value)
        if key in MANUAL:
            links = row.get("retest_of", [])
            if (not isinstance(links, list) or not all(isinstance(value, str) for value in links)
                    or set(links) != groups[key]):
                yield "retest"


def review(site, checks, now):
    """A closed incident requires a fresh check and a subsequent operator decision."""
    blocked = [row["id"] for row in checks if row["status"] != "passed"]
    recorded = {row["id"]: row.get("recorded_at", 0) for row in checks}
    if not site_plan.matches(site, checks, now, TTL):
        blocked.append("plan")
    # A form's completion or edit time cannot establish that a new run started.
    retested = {row["id"]: row.get("started_at") or 0 for row in checks}
    events = []
    try:
        incidents = _incidents.validate_python(site.get("incidents"), strict=True)
        if len({event.reference for event in incidents}) != len(incidents):
            raise ValueError
        for event in incidents:
            if (event.check not in recorded or not 0 < event.at <= now
                    or (event.disposition == "open") != (event.resolved_at is None)
                    or event.resolved_at is not None and not event.at <= event.resolved_at <= now):
                raise ValueError
            events.append(event.model_dump(include={"check", "at", "disposition", "resolved_at"}))
            if event.resolved_at is None:
                blocked.append("open_incident")
            elif retested[event.check] <= event.resolved_at:
                blocked.append("retest")
        blocked.extend(_manual_blockers(site, incidents))
    except ValueError:
        blocked.append("incident_log")
        events.clear()
    decision = "pending"
    reviewed_at = None
    try:
        record = Review.model_validate(site.get("review"))
        if (not 0 <= now - record.at < TTL or record.at < max(recorded.values())
                or record.disposition == "approved" and record.evidence_digest != site_plan.review_digest(site)):
            blocked.append("review")
        elif record.disposition == "hold" or not blocked:
            decision, reviewed_at = record.disposition, record.at
            if decision != "approved":
                blocked.append("hold")
    except (ValueError, RecursionError):
        blocked.append("review")
    return dict(complete=not blocked, blockers=list(dict.fromkeys(blocked)), incidents=events,
                decision=decision, reviewed_at=reviewed_at)
