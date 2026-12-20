"""Owner-scoped accounting checkpoints, committed atomically with the venue import."""
from bisect import bisect_left
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Index, String, select
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import venue_book as book
from .venue_client_transport import VenueError

DAY = 86_400
PENDING = -1


class VenueDay(ExchangeBase):
    __tablename__ = "exchange_venue_days"

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    opened_at: Mapped[int] = mapped_column(BigInteger)
    through: Mapped[int] = mapped_column(BigInteger)
    opening: Mapped[dict] = mapped_column(JSONB)
    closing: Mapped[dict] = mapped_column(JSONB)
    lines: Mapped[list] = mapped_column(JSONB)
    points: Mapped[list] = mapped_column(JSONB)
    gaps: Mapped[list] = mapped_column(JSONB, default=list)
    count: Mapped[int]
    blocked: Mapped[bool]
    issues: Mapped[list] = mapped_column(JSONB)
    ticket_id: Mapped[int | None]


class VenuePosting(ExchangeBase):
    __tablename__ = "exchange_venue_postings"
    __table_args__ = (Index("ix_venue_posting_day", "owner", "binding", "day", "at", "event_key"),)

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(112), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    # NULL = seen in opening history. -1 = prefix received without closing evidence.
    day: Mapped[int | None]
    data: Mapped[dict] = mapped_column(JSONB)


def _query(model, account):
    return select(model).where(model.owner == account.owner, model.binding == account.binding)


def _mark(view, at):
    value, unpriced = book.valuation(view["balances"])
    return dict(at=at, usdt=book.money(value), unpriced=unpriced)


def _open(db, account, at, view, prior=None):
    closing = book.amounts(view)
    start = prior.closing if prior else closing
    day = VenueDay(owner=account.owner, binding=account.binding, day=at // DAY,
                   opened_at=prior.through if prior else at, through=at, opening=start, closing=closing,
                   lines=book.statement(start, closing, []), points=[_mark(view, at)], count=0,
                   blocked=False, issues=[])
    db.add(day)
    return day


async def _ingest(db, account, accepted, movements, opening):
    """History overlap can cross both a day boundary and the first complete snapshot."""
    rows = {key: value for key, value in accepted if value["kind"] != "order"}
    enrichable = set(rows)
    for m in movements:
        rows[m["kind"] + ":" + m["id"]] = m
    keys = list(rows)
    conflicts = False
    for i in range(0, len(keys), 8000):
        chunk = keys[i:i + 8000]
        known = await db.scalars(_query(VenuePosting, account).where(VenuePosting.event_key.in_(chunk)))
        saved = {p.event_key: p for p in known}
        for key in chunk:
            data = rows[key]
            item = book.posting(data)
            if existing := saved.get(key):
                if existing.data != item:
                    # The history importer has already verified every existing
                    # event field. An order ID or realized P&L can arrive late.
                    more_precise = ("millisecond" not in existing.data and "millisecond" in item
                                    and item == {**existing.data, "millisecond": item["millisecond"]})
                    if (key in enrichable or more_precise) and existing.at == data["at"]:
                        existing.data = item
                        if existing.day is not None:
                            existing.day = PENDING
                    else:
                        conflicts = True
                continue
            day = None if opening is None or data["at"] < opening else PENDING
            db.add(VenuePosting(owner=account.owner, binding=account.binding, event_key=key, day=day,
                                at=data["at"], data=item))
    await db.flush()
    return conflicts


async def _assign(db, account, current):
    """A late receipt belongs to the first close that observed its settlement interval."""
    pending = await db.scalars(_query(VenuePosting, account).where(VenuePosting.day == PENDING))
    pending = list(pending)
    if not pending:
        return {}
    earliest = min(p.at for p in pending)
    spans = list(await db.scalars(_query(VenueDay, account).where(
        VenueDay.through >= earliest,
    ).order_by(VenueDay.day)))
    closes = [d.through for d in spans]
    changed = {}
    for p in pending:
        index = bisect_left(closes, p.at)
        # Reads include the second in which balances arrived. The two
        # observations can share that second even when the account has changed.
        destination = spans[index] if index < len(spans) else current
        p.day = destination.day
        changed[p.day] = destination
    await db.flush()
    return changed


async def _sum(db, account, day, previous, observed_from, cash_through):
    rows = await db.scalars(select(VenuePosting.data).where(
        VenuePosting.owner == account.owner, VenuePosting.binding == account.binding, VenuePosting.day == day.day,
    ).order_by(VenuePosting.at, VenuePosting.data["millisecond"].as_integer().nulls_last(),
               VenuePosting.event_key))
    items = list(rows)
    day.lines = book.statement(day.opening, day.closing, items)
    day.count = len(items)
    day.gaps = book.checkpoints(day.gaps, previous, day.lines, items, day.through,
                                observed_from=observed_from, cash_through=cash_through)
    issues = []
    if day.gaps:
        issues.append("intraday_gap")
    if any(p.get("incomplete") for p in items):
        issues.append("missing_receipt")
    if any(Decimal(line["difference"]) for line in day.lines):
        issues.append("ledger_difference")
    day.issues, day.blocked = issues, bool(issues)


async def reconcile(db, account, previous, data, accepted, movements, observed_at, changes, *,
                    observed_from=None, cash_through=None):
    """A fresh balance can never replace the opening of an unresolved statement."""
    from .order_index import receipt_gap

    days = _query(VenueDay, account)
    first = await db.scalar(days.order_by(VenueDay.day).limit(1))
    latest = await db.scalar(days.order_by(VenueDay.day.desc()).limit(1)) if first else None
    # Upgrade an existing installation or restored pre-V5 backup in place.
    # A partial V5 import has no usable opening and must not become one.
    legacy = previous.data
    restored = "restore_required" in legacy.get("changes", ()) or legacy.get("restoring")
    if not first and legacy.get("ledger"):
        changes.append("checkpoint_missing")
    if not first and previous.synced_at and "ledger" not in legacy and "balances" in legacy:
        first = latest = _open(db, account, previous.synced_at, legacy)
    if not book.balanced(data):
        changes.append("balance_mismatch")
    if latest and observed_at < latest.through:
        changes.append("clock_regressed")
    if await _ingest(db, account, accepted, movements, first.opened_at if first else None):
        changes.append("event_conflict")
    if changes or not data["complete"]:
        data["complete"] = False
        changes.append("incomplete")
    else:
        gap = await receipt_gap(db, account, first.opened_at if first else observed_at)
        # The order index checks cumulative quantity across days. A late
        # order proof can resolve a prior close even without a new posting.
        if not gap:
            blocked = await db.scalars(days.where(VenueDay.blocked))
            for day in blocked:
                if "fill_mismatch" in day.issues:
                    day.issues = [issue for issue in day.issues if issue != "fill_mismatch"]
                    day.blocked = bool(day.issues)
        previous_close = latest.closing if latest else book.amounts(data)
        if not latest or latest.day < observed_at // DAY:
            latest = _open(db, account, observed_at, data, latest)
            first = first or latest
        else:
            latest.through, latest.closing = observed_at, book.amounts(data)
            # One priced observation per five-minute bucket. Keep the
            # opening point when there is a second sample in its bucket.
            points = latest.points
            replace = len(points) > 1 and points[-1]["at"] // 300 == observed_at // 300
            latest.points = points[:len(points) - int(replace)] + [_mark(data, observed_at)]
        await db.flush()
        changed = await _assign(db, account, latest)
        if latest.closing != previous_close:
            changed[latest.day] = latest
        for day in changed.values():
            await _sum(db, account, day, previous_close if day is latest else day.closing,
                       observed_from if day is latest else None, cash_through if day is latest else None)
        if gap and "fill_mismatch" not in latest.issues:
            latest.issues = [*latest.issues, "fill_mismatch"]
            latest.blocked = True
        await db.flush()
        unresolved = await db.scalar(days.where(VenueDay.blocked).order_by(VenueDay.day).limit(1))
        if unresolved:
            changes.extend(unresolved.issues)
            changes.extend(f"{line['asset']} {Decimal(line['difference']):+f}" for line in unresolved.lines
                           if Decimal(line["difference"]))
    data["ledger"] = bool(first or legacy.get("ledger"))
    if restored and changes:
        changes.append("restore_required")
        data["restoring"] = True


def _date(day):
    return datetime.fromtimestamp(day * DAY, UTC).date().isoformat()


def _brief(day):
    return dict(day=day.day, date=_date(day.day), through=day.through, blocked=day.blocked,
                ticket_id=day.ticket_id, closing=day.points[-1])


async def report(db, account, day=None, offset=0, before=None):
    """The caller selects a configured account. No raw binding, keys or wallet addresses."""
    days = _query(VenueDay, account)
    window = days.where(VenueDay.day < before) if before is not None else days
    recent = list(await db.scalars(window.order_by(VenueDay.day.desc()).limit(31)))
    earliest = await db.scalar(days.where(VenueDay.blocked).order_by(VenueDay.day).limit(1))
    result = dict(owner_id=account.owner, account=account.id, days=[_brief(d) for d in recent[:30]],
                  more=len(recent) > 30, unresolved=_brief(earliest) if earliest else None, statement=None)
    if day is None and not recent:
        return result
    chosen = (await db.scalar(days.where(VenueDay.day == day))) if day is not None else recent[0]
    if chosen is None:
        raise VenueError("not_found")
    query = _query(VenuePosting, account).where(VenuePosting.day == chosen.day).order_by(
        VenuePosting.at.desc(), VenuePosting.data["millisecond"].as_integer().desc().nulls_last(),
        VenuePosting.event_key.desc(),
    )
    items = await db.scalars(query.limit(50).offset(offset))
    result.update(statement=dict(**_brief(chosen), reference=chosen.reference, opened_at=chosen.opened_at,
                                 issues=chosen.issues, gaps=chosen.gaps, lines=chosen.lines, points=chosen.points, count=chosen.count,
                                 entries=[p.data for p in items], offset=offset))
    return result


async def ticket(db, account, reference):
    from .helpdesk import dispatch

    day = await db.scalar(_query(VenueDay, account).where(VenueDay.reference == reference).with_for_update())
    if not day:
        raise VenueError("not_found")
    if not day.ticket_id:
        if not day.blocked:
            raise VenueError("conflict")
        # The two ORMs use separate transactions. An opaque statement ID and
        # stable payload make retries safe after a lost helpdesk acknowledgement.
        case = await dispatch(db.get_bind().url, account.owner, False, payload=dict(
            request_id=day.reference, category="assets", title=f"Account reconciliation · {_date(day.day)} UTC",
            text=f"Review statement {day.reference}. Compare missing receipts before resuming execution.",
        ))
        day.ticket_id = case["id"]
        await db.commit()
    return dict(ticket_id=day.ticket_id)
