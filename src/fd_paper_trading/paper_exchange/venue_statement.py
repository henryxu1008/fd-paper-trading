"""Owner-scoped accounting checkpoints, committed atomically with the venue import."""
from bisect import bisect_left
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Index, String, select
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from . import venue_book as book
from .venue_client_transport import VenueError

DAY = 86_400
PENDING = -1
OPENING = -2


class VenueDay(ExchangeBase):
    __tablename__ = "exchange_venue_days"

    owner: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    opened_at: Mapped[int] = mapped_column(BigInteger)
    through: Mapped[int] = mapped_column(BigInteger)
    observed_from: Mapped[int | None] = mapped_column(BigInteger)
    cash_through: Mapped[int | None] = mapped_column(BigInteger)
    opening: Mapped[dict] = mapped_column(JSONB)
    boundary: Mapped[dict | None] = mapped_column(JSONB)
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
    # NULL = included in the opening. Negative values await settlement evidence.
    day: Mapped[int | None]
    data: Mapped[dict] = mapped_column(JSONB)


def _query(model, account):
    return select(model).where(model.owner == account.owner, model.binding == account.binding)


def _mark(view, at):
    value, unpriced = book.valuation(view["balances"])
    return dict(at=at, usdt=book.money(value), unpriced=unpriced)


def _open(db, account, at, view, prior=None, *, requested=None):
    closing = book.amounts(view)
    start = prior.closing if prior else closing
    opened_at = prior.through if prior else (at if requested is None else requested)
    boundary = dict(cash=at, through=at, count=0)
    day = VenueDay(owner=account.owner, binding=account.binding, day=at // DAY,
                   opened_at=opened_at, through=at, opening=start, closing=closing,
                   lines=book.statement(start, closing, []), points=[_mark(view, at)], count=0,
                   blocked=False, issues=[], boundary=boundary)
    db.add(day)
    return day


async def _ingest(db, account, accepted, movements, first, requested):
    """History overlap can cross both a day boundary and the first complete snapshot."""
    rows = {key: value for key, value in accepted if value["kind"] != "order"}
    enrichable = set(rows)
    for m in movements:
        rows[m["kind"] + ":" + m["id"]] = m
    # A receipt can be missing from the opening history even if the
    # balance already included it. Its settlement time, not the page on
    # which it arrived, determines whether the opening is uncertain.
    start = first.opened_at if first else requested
    boundary = first.boundary if first else None
    staged = 0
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
                        if existing.day is not None and existing.day != OPENING:
                            existing.day = PENDING
                    else:
                        conflicts = True
                continue
            day = None
            if data["at"] >= start:
                if not book.informational(item) and (not first or (boundary and data["at"] <= boundary["through"])):
                    day = OPENING
                    staged += 1
                else:
                    day = PENDING
            db.add(VenuePosting(owner=account.owner, binding=account.binding, event_key=key, day=day,
                                at=data["at"], data=item))
    if boundary and staged:
        first.boundary = dict(boundary, count=boundary["count"] + staged)
    await db.flush()
    return conflicts


async def _items(db, account, day, *limits, first=None):
    periods = VenuePosting.day.between(first.day, day.day) if first else VenuePosting.day == day.day
    return list(await db.scalars(select(VenuePosting.data).where(
        VenuePosting.owner == account.owner, VenuePosting.binding == account.binding,
        periods, *limits,
    ).order_by(*_order())))


def _read_start(day):
    return day.through if day.observed_from is None else day.observed_from


def _comparison(day):
    return dict(day=day.day, until=day.through, closing=day.closing,
                requested=day.observed_from, next_cash=day.cash_through)


def _cut(receipts, opening, entries, check, cash, corroborate=None):
    lines = book.statement(opening, check["closing"], entries)
    following = (p for p in entries if check.get("requested", check["until"] + 1) <= p["at"])
    return book.receipts_after_sample(receipts, lines, cash, following=following,
                                      next_cash=check.get("next_cash"), corroborate=corroborate)


async def _rollover(db, account, earlier, later, changed):
    """The final sample can precede a payment during the same read.

    Only move a whole, ordered group if both statements corroborate the
    cutoff. Never net unexplained differences from different periods.
    """
    window = VenuePosting.at.between(_read_start(earlier), earlier.through)
    rows = list(await db.scalars(_query(VenuePosting, account).where(
        VenuePosting.day == earlier.day, window,
    ).order_by(*_order())))
    rows = [p for p in rows if not book.informational(p.data)]
    if not rows or (earlier.boundary or {}).get("count"):
        return
    check = later.boundary or {}
    if "until" not in check:
        return  # No independent balance survived this restore.
    entries = await _items(db, account, later, VenuePosting.at <= check["until"])
    cash = earlier.through if earlier.cash_through is None else earlier.cash_through
    before = await _items(db, account, earlier, ~window)
    prior = {r["asset"]: r["expected"] for r in book.statement(earlier.opening, earlier.closing, before)}

    affected = {leg["asset"] for p in rows for leg in p.data["legs"]}
    gaps = [g for g in earlier.gaps if g["asset"] in affected and g["at"] >= _read_start(earlier)]

    def balanced_after_move(selected):
        retained = [p.data for i, p in enumerate(rows) if i not in selected]
        if any(Decimal(r["difference"]) for r in book.statement(prior, earlier.closing, retained)):
            return False
        return not gaps or book.observes(gaps, earlier.opening, before + retained, earlier.through)

    chosen = _cut([p.data for p in rows], later.opening, entries, check, cash, balanced_after_move)
    if not chosen:
        return
    for i in chosen:
        rows[i].day = later.day
    changed[earlier.day], changed[later.day] = earlier, later
    await db.flush()


async def _assign(db, account, current):
    """Map late receipts to the first covering close, before resolving sampling uncertainty."""
    pending = list(await db.scalars(_query(VenuePosting, account).where(VenuePosting.day == PENDING)))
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
        destination = spans[index] if index < len(spans) else current
        if p.at < destination.opened_at:
            p.day = None  # informational postings from an incomplete prefix
            continue
        p.day = destination.day
        changed[p.day] = destination
    await db.flush()
    return changed


async def _revisit(db, account, changed, previous, current):
    """A late posting can corroborate either side of its settlement period.

    Walk actual observations, including after days without any samples.
    A successful transfer adds the receiving statement to the same pass.
    """
    touched = set(changed)
    if previous:
        touched.add(current.day)
    if not touched:
        return
    first = changed.get(min(touched), current)
    start = min(first.day, first.opened_at // DAY)
    periods = await db.scalars(_query(VenueDay, account).with_only_columns(VenueDay.day).where(
        VenueDay.day >= start,
    ).order_by(VenueDay.day))
    for left, right in pairwise(periods):
        if left in changed or right in touched:
            earlier = await db.get(VenueDay, (account.owner, account.binding, left))
            later = await db.get(VenueDay, (account.owner, account.binding, right))
            if earlier.through == later.opened_at and earlier.closing == later.opening:
                await _rollover(db, account, earlier, later, changed)


async def _opening(db, account, first, current, initial, requested, cash_through, changed):
    """Settle opening uncertainty against the first independent balance.

    Keep the original comparison when a history page is late. A subsequent
    unrelated balance change must never be able to consume the same proof.
    """
    check = first.boundary
    if not check:
        return
    if not initial:
        # Retain this independent comparison even when there are no
        # candidates yet. History can be delayed longer than this read.
        if "day" not in check and requested > check["through"]:
            first.boundary = check = dict(check, **_comparison(current))
        if not check["count"]:
            return
    rows = list(await db.scalars(_query(VenuePosting, account).where(
        VenuePosting.day == OPENING,
    ).order_by(*_order())))
    if initial:
        for p in rows:
            if p.at < requested:
                p.day = None  # prefix of a partial import before this opening
        count = sum(p.day == OPENING for p in rows)
        first.boundary = dict(check, cash=cash_through, count=count)
        if count:
            changed[first.day] = first
        return

    changed[first.day] = first
    target = current
    if "day" in check:
        target = await db.get(VenueDay, (account.owner, account.binding, check["day"]))
    if target is None or len(rows) != check["count"]:
        return  # A partial restore cannot certify the opening.
    until = check.get("until", current.through)
    # A comparison in a later period still starts at the original
    # opening. The intervening close can contain same-second movements.
    entries = await _items(db, account, target, VenuePosting.at <= until, first=first)
    closing = check.get("closing", current.closing)
    receipts = [p.data for p in rows]
    first.boundary = check = dict(check, incomplete=any(p.get("incomplete") for p in receipts))
    comparison = check if "until" in check else dict(until=until, closing=closing)
    # An observed intermediate balance can distinguish equal or
    # offsetting receipts on the two reads, even if the close is flat.
    affected = {leg["asset"] for p in receipts for leg in p["legs"]}
    gaps = [g for g in first.gaps if g["at"] <= check["through"] and g["asset"] in affected]
    prior = [p for p in entries if p["at"] <= check["through"]] if gaps else []

    def observed(selected):
        return book.observes(gaps, first.opening, prior + [receipts[i] for i in selected], check["through"])

    chosen = _cut(receipts, first.opening, entries, comparison, check["cash"], observed if gaps else None)
    if not chosen and requested <= check["through"]:
        # A repeated unchanged sample within the same second cannot
        # establish on which side of the opening a receipt settled.
        return
    if chosen is None:
        return
    # The comparison date is evidence, not the booking date. Let the
    # normal adjacent-period check move only the proven post-close suffix.
    for i, p in enumerate(rows):
        p.day = first.day if i in chosen else None
    first.boundary = dict(check, count=0, incomplete=False)
    changed[target.day] = target
    await db.flush()


def _order():
    return (VenuePosting.at, VenuePosting.data["millisecond"].as_integer().nulls_last(), VenuePosting.event_key)


async def _sum(db, account, day, previous, observed_from, cash_through):
    items = await _items(db, account, day)
    day.lines = book.statement(day.opening, day.closing, items)
    day.count = len(items)
    day.gaps = book.checkpoints(day.gaps, previous, day.lines, items, day.through,
                                observed_from=observed_from, cash_through=cash_through)
    issues = []
    if (day.boundary or {}).get("count"):
        issues.append("opening_pending")
    if day.gaps:
        issues.append("intraday_gap")
    if (day.boundary or {}).get("incomplete") or any(p.get("incomplete") for p in items):
        issues.append("missing_receipt")
    if any(Decimal(line["difference"]) for line in day.lines):
        issues.append("ledger_difference")
    day.issues, day.blocked = issues, bool(issues)


async def reconcile(db, account, previous, data, accepted, movements, observed_at, changes, *,
                    observed_from=None, cash_through=None):
    """A fresh balance can never replace the opening of an unresolved statement."""
    from .order_index import receipt_gap
    from .venue_accounts import anchor_partial_orders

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
    initial = first is None
    requested = observed_at if observed_from is None else observed_from
    if await _ingest(db, account, accepted, movements, first, requested):
        changes.append("event_conflict")
    if changes or not data["complete"]:
        data["complete"] = False
        changes.append("incomplete")
    else:
        if initial:
            await anchor_partial_orders(db, account, requested)
        gap = await receipt_gap(db, account, first.opened_at if first else requested)
        # The order index checks cumulative quantity across days. A late
        # order proof can resolve a prior close even without a new posting.
        if not gap:
            blocked = await db.scalars(days.where(VenueDay.blocked))
            for day in blocked:
                if "fill_mismatch" in day.issues:
                    day.issues = [issue for issue in day.issues if issue != "fill_mismatch"]
                    day.blocked = bool(day.issues)
        previous_close = latest.closing if latest else book.amounts(data)
        previous_day = latest if latest and latest.day < observed_at // DAY else None
        if not latest or previous_day:
            latest = _open(db, account, observed_at, data, latest, requested=requested)
            first = first or latest
        else:
            latest.through, latest.closing = observed_at, book.amounts(data)
            # One priced observation per five-minute bucket. Keep the
            # opening point when there is a second sample in its bucket.
            points = latest.points
            replace = len(points) > 1 and points[-1]["at"] // 300 == observed_at // 300
            latest.points = points[:len(points) - int(replace)] + [_mark(data, observed_at)]
        latest.observed_from = requested
        latest.cash_through = observed_at if cash_through is None else cash_through
        if previous_day:
            latest.boundary = dict(latest.boundary, **_comparison(latest))
        await db.flush()
        changed = await _assign(db, account, latest)
        await _opening(db, account, first, latest, initial, requested, latest.cash_through, changed)
        await _revisit(db, account, changed, previous_day, latest)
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
