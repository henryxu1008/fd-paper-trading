"""Read-only operational views. No wallet reads, writes or settlement."""

import csv
from datetime import UTC, date, datetime
from io import StringIO
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, or_, select

from ..api.errors import APIError
from ..persistence.models import User
from .access import AdminAudit, Login, live
from .catalogue import DAY, PAIRS
from .models import CopyPlan, PriceAlert, Publication, Trade
from .rules import number


class AuditFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["grant_admin", "revoke_admin", "credit", "debit", "enable", "disable", "revoke"] | None = None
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
    writer.writerow(("id", "time_utc", "actor", "target", "action", "amount_usdt", "reason"))
    for row in rows:
        writer.writerow((row.id, datetime.fromtimestamp(row.time, UTC).isoformat(), _cell(row.actor),
                         _cell(row.target), _cell(row.action), number(row.amount), _cell(row.reason)))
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
        elif not PAIRS[row["symbol"]].is_open(now):
            quotes["closed"] += 1
        else:
            quotes["open" if row["open"] else "stale"] += 1
    worker = state.exchange_sweeper
    cycle = worker.last_cycle
    running = bool(worker.task and not worker.task.done())
    status = ("stopped" if not running else "starting" if not cycle else
              "delayed" if now - cycle["at"] > 3 * state.exchange_tape.tick + 10 else
              "error" if cycle["failures"] else "ok")
    return {"time": now, "source": state.exchange_tape.name, "counts": dict(counters), "quotes": quotes,
            "worker": {"status": status, "last": cycle, "failures": worker.failures}}
