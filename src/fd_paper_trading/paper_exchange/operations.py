"""Read-only operational views. No wallet reads, writes or settlement."""

import csv
from datetime import UTC, date, datetime
from io import StringIO
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import BigInteger, Numeric, cast, extract, func, literal, or_, select, tuple_, union_all

from ..api.errors import APIError
from ..persistence.models import User
from .access import AdminAudit, Login, live
from .catalogue import DAY
from .governance import Participation
from .matching import FILLS
from .models import CopyPlan, Entry, PriceAlert, Publication, Trade
from .rules import number


class AuditFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["grant_admin", "revoke_admin", "credit", "debit", "enable", "disable", "revoke",
                    "social_hide", "social_dismiss", "set_role", "settings", "activity", "announcement",
                    "analytics_export", "audit_export"] | None = None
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
    if row.action == "set_role" and fields:
        return f"{fields['previous_role']} → {fields['role']}"
    if row.action == "settings" and fields:
        return f"enrollment_open={int(fields['enrollment_open'])} · claims_open={int(fields['claims_open'])}"
    if row.action in ("activity", "announcement") and fields:
        return f"v{fields.get('revision', 0) + 1} · published={int(fields['published'])}"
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
    db.add(AdminAudit(actor=actor.email, action=action, target=target, reason="CSV export", intent=filters))
    await db.commit()


async def analytics(db, now: int, days: int) -> dict:
    """Window and UTC-day unique counts from one statement, without account identifiers in the result."""
    start = (now // DAY - days + 1) * DAY
    # Registration is a UTC timestamp. Use a half-open boundary to include
    # registrations in the current second without rounding fractional times.
    zero = literal(0, Numeric(30, 8))
    events = union_all(
        select(cast(func.floor(extract("epoch", User.created_at)), BigInteger).label("ts"),
               User.id.label("uid"), literal("registration").label("kind"), zero.label("fee"))
        .where(User.created_at >= datetime.fromtimestamp(start, UTC),
               User.created_at < datetime.fromtimestamp(now + 1, UTC)),
        select(Entry.occurred_at, Entry.user_id, literal("fill"), func.coalesce(Entry.fee, zero))
        .where(Entry.kind.in_(FILLS), Entry.occurred_at.between(start, now)),
        select(Participation.joined, Participation.user_id, literal("participant"), zero)
        .where(Participation.joined.between(start, now)),
    ).subquery()
    day = (events.c.ts // DAY) * DAY
    fills = events.c.kind == "fill"
    query = select(
        day.label("day"),
        func.count().filter(events.c.kind == "registration").label("registrations"),
        func.count(events.c.uid.distinct()).filter(fills).label("traders"),
        func.count().filter(fills).label("fills"),
        func.coalesce(func.sum(events.c.fee), zero).label("fees"),
        func.count(events.c.uid.distinct()).filter(events.c.kind == "participant").label("participants"),
    ).group_by(func.grouping_sets(tuple_(day), tuple_()))
    grouped = {r.day: dict(registrations=r.registrations, traders=r.traders, fills=r.fills,
                           participants=r.participants, fees=number(r.fees)) for r in await db.execute(query)}
    empty = dict(registrations=0, traders=0, fills=0, participants=0, fees="0")
    return dict(days=days, start=start, as_of=now, totals=grouped[None],
                daily=[dict(day=ts, **grouped.get(ts, empty)) for ts in range(start, now + 1, DAY)])


def analytics_csv(report):
    # Static column allowlist. Nothing entered by a user is interpolated.
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(("day_utc", "registrations", "traders", "fills", "fees_usdt", "participants"))
    for row in report["daily"] + [report["totals"]]:
        day = datetime.fromtimestamp(row["day"], UTC).date().isoformat() if "day" in row else "TOTAL"
        writer.writerow((day, row["registrations"], row["traders"], row["fills"], row["fees"], row["participants"]))
    return "\ufeff" + buffer.getvalue()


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
    from .supervision import summary

    platform = state.exchange_runtime.snapshot()
    platform["services"] = await summary(db)
    job = platform["jobs"]["settlement"]
    cycle = ({"at": job["at"], "wallets": job["processed"], "duration_ms": job["duration_ms"],
              "failures": job["failed"]} if job["runs"] else None)
    return {"time": now, "source": state.exchange_tape.name, "counts": dict(counters), "quotes": quotes,
            "worker": {"status": job["status"], "last": cycle, "failures": job["failures"]},
            "platform": platform}
