"""Read-only operational views. No wallet reads, writes or settlement."""

import csv
import re
from datetime import UTC, date, datetime
from io import StringIO
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, or_, select

from ..errors import APIError
from ..persistence.models import User
from . import incidents
from .access import AdminAudit, Login, live
from .behavior_report import analytics as analytics, analytics_csv as analytics_csv
from .catalogue import DAY
from .models import CopyPlan, PriceAlert, Publication, Trade
from .rules import number


class AuditFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["grant_admin", "revoke_admin", "credit", "debit", "enable", "disable", "revoke",
                    "social_hide", "social_dismiss", "social_restore", "social_uphold",
                    "set_role", "settings", "activity", "announcement",
                    "analytics_export", "audit_export", "metrics_export", "capacity_export",
                    "incident_acknowledge", "incident_handle", "incident_verify",
                    "identity_review", "identity_material_view", "timed_option_terms"] | None = None
    q: str = Field("", max_length=320)
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("The date range is reversed")
        return self

    def statement(self):
        query = select(AdminAudit)
        if self.q:
            query = query.where(or_(
                AdminAudit.actor.icontains(self.q, autoescape=True),
                AdminAudit.target.icontains(self.q, autoescape=True),
            ))
        if self.action:
            query = query.where(AdminAudit.action == self.action)
        epoch = date(1970, 1, 1)
        if self.start:
            query = query.where(AdminAudit.time >= (self.start - epoch).days * DAY)
        if self.end:
            query = query.where(AdminAudit.time < ((self.end - epoch).days + 1) * DAY)
        return query.order_by(AdminAudit.id.desc())


class AuditPage(AuditFilters):
    before: int | None = Field(None, gt=0, le=2**63 - 1)


def audit_change(row):
    """Display only fixed, non-secret parts of a change. Never expose draft text."""
    fields = (row.intent or {}).get("fields", {})
    if (row.action in incidents.ACTIONS and isinstance(fields, dict) and type(fields.get("revision")) is int
            and isinstance(row.intent.get("active"), bool) and isinstance(row.intent.get("observable"), bool)):
        return (f"v{fields['revision']} → v{row.id} · active={int(row.intent['active'])} "
                f"· observable={int(row.intent['observable'])}")
    if row.action == "set_role" and fields:
        return f"{fields['previous_role']} → {fields['role']}"
    if (row.action == "identity_review" and isinstance(fields, dict)
            and fields.get("decision") in ("approved", "rejected", "needs_documents")):
        return fields["decision"]
    if row.action == "settings" and fields:
        return f"enrollment_open={int(fields['enrollment_open'])} · claims_open={int(fields['claims_open'])}"
    if row.action in ("activity", "announcement") and fields:
        return f"v{fields.get('revision', 0) + 1} · published={int(fields['published'])}"
    if row.action in ("metrics_export", "capacity_export") and row.intent:
        snapshot = row.intent.get("snapshot")
        if isinstance(snapshot, str) and re.fullmatch("[0-9a-f]{64}", snapshot):
            return f"SHA-256 {snapshot}"
    if row.action == "analytics_export" and row.intent:
        start, end, snapshot = (row.intent.get(k) for k in ("start", "end", "snapshot"))
        if type(start) is int and type(end) is int and isinstance(snapshot, str) and re.fullmatch("[0-9a-f]{64}", snapshot):
            return f"{start} → {end} · {snapshot}"
    return ""


def _cell(value: str) -> str:
    # Keep user-entered text in one quoted field. Neutralize formula prefixes
    # after leading whitespace, including common full-width variants.
    stripped = value.lstrip().lstrip("\ufeff").lstrip()
    if stripped.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


async def audit_csv(db, filters: AuditFilters) -> str:
    # Keep the admin transaction bounded. Never silently truncate an export.
    limit = 10_000
    rows = (await db.scalars(filters.statement().limit(limit + 1))).all()
    if len(rows) > limit:
        raise APIError("export_limit", "Narrow the audit filters to 10000 records or fewer", 422)
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(("id", "time_utc", "actor", "target", "action", "amount_usdt", "reason", "change"))
    for row in rows:
        writer.writerow((row.id, datetime.fromtimestamp(row.time, UTC).isoformat(), _cell(row.actor),
                         _cell(row.target), _cell(row.action), number(row.amount), _cell(row.reason),
                         _cell(audit_change(row))))
    return "\ufeff" + buffer.getvalue()


async def record_export(db, actor, action, target, filters):
    reason = {"metrics_export": "Prometheus export", "capacity_export": "Capacity export"}.get(action, "CSV export")
    db.add(AdminAudit(actor=actor.email, action=action, target=target, reason=reason, intent=filters))
    await db.commit()


async def overview(db, state) -> dict:
    """One SQL snapshot and the same market subscription used by the UI."""
    def count(model, *where):
        return select(func.count()).select_from(model).where(*where).scalar_subquery()

    counters = (await db.execute(select(
        count(User).label("accounts"), count(User, User.is_active).label("enabled"),
        count(Login, *live(state.exchange_instance)).label("sessions"),
        count(Trade, Trade.status == "PENDING").label("pending"),
        count(Trade, Trade.status == "ACTIVE").label("positions"),
        count(CopyPlan, CopyPlan.status == "RUNNING").label("running"),
        count(CopyPlan, CopyPlan.status == "PAUSED").label("paused"),
        count(CopyPlan, CopyPlan.status.in_(("EXITING", "SELLING"))).label("selling"),
        count(Publication).label("publications"), count(PriceAlert).label("alerts"),
    ))).mappings().one()
    now = state.exchange_clock()
    snapshot = await state.exchange_feed.market(now, None, "1m", 240)
    quotes = {"open": 0, "closed": 0, "stale": 0, "unavailable": 0}
    for row in snapshot["markets"]:
        if row.get("source") == "unavailable":
            quotes["unavailable"] += 1
        elif not row["session"]["open"]:
            quotes["closed"] += 1
        else:
            quotes["open" if row["open"] else "stale"] += 1
    platform = await incidents.snapshot(db, state)
    job = platform["jobs"]["settlement"]
    cycle = ({"at": job["at"], "wallets": job["processed"], "duration_ms": job["duration_ms"],
              "failures": job["failed"]} if job["runs"] else None)
    return {"time": now, "source": state.exchange_tape.name, "counts": dict(counters), "quotes": quotes,
            "worker": {"status": job["status"], "last": cycle, "failures": job["failures"]},
            "platform": platform, "incidents": await incidents.board(db, platform),
            "quality": state.telemetry.recent.quality()}
