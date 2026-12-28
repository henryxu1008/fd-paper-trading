"""De-identified operational aggregates from committed local practice records."""
import csv
import hashlib
import json
from datetime import UTC, datetime
from io import StringIO

from sqlalchemy import BigInteger, Numeric, String, cast, extract, false, func, literal, select, tuple_, union_all

from ..persistence.models import User
from .access import SecurityEvent
from .activity_models import Participation
from .catalogue import DAY
from .ledger_facts import FILLS, ORDER_FILLS, number
from .ledger_projection import manual_order_key
from .models import Entry, Trade


def _events(start, end):
    """Each accepted order, strategy launch and fill contributes exactly once."""
    fills = select(
        Entry.user_id.label("uid"), Entry.occurred_at.label("ts"), Entry.trade_id, Entry.kind, Entry.fee,
    ).where(Entry.kind.in_(FILLS), Entry.occurred_at.between(start, end)).cte()

    # Ask about older executions only once per observed account. A later
    # wallet reset does not erase that user's first recorded trading day.
    earliest = select(fills.c.uid, func.min(fills.c.ts).label("ts")).group_by(fills.c.uid).subquery()
    first = select(earliest).where(~select(Entry.sequence).where(
        Entry.user_id == earliest.c.uid, Entry.occurred_at < start, Entry.kind.in_(FILLS),
    ).exists()).cte()

    # The parent's mutable final status cannot tell us when it first traded.
    # Reuse order-centre grouping for GTC children. Exits, cancellations and
    # funding never convert a new order, even if they carry its trade id.
    root = manual_order_key()
    matched = select(fills.c.uid, root.label("root"), func.max(fills.c.ts).label("last_fill")).join_from(
        fills, Trade, (Trade.id == fills.c.trade_id) & (Trade.user_id == fills.c.uid),
    ).where(fills.c.kind.in_(ORDER_FILLS)).group_by(fills.c.uid, root).cte()

    def event(ts, uid, source, *, kind=None, fee=None, initial=None, filled=None):
        return select(
            ts.label("ts"), uid.label("uid"), literal(source).label("source"),
            (cast(None, String) if kind is None else kind).label("kind"),
            (cast(None, Numeric(30, 8)) if fee is None else fee).label("fee"),
            (false() if initial is None else initial).label("initial"),
            (false() if filled is None else filled).label("filled"),
        )

    return union_all(
        # Use half-open timestamp bounds to include fractional registrations.
        event(cast(func.floor(extract("epoch", User.created_at)), BigInteger), User.id, "registration")
        .where(User.created_at >= datetime.fromtimestamp(start, UTC),
               User.created_at < datetime.fromtimestamp(end + 1, UTC)),
        event(SecurityEvent.time, SecurityEvent.user_id, "login").where(
            SecurityEvent.action == "login", SecurityEvent.time.between(start, end)),
        event(Participation.joined, Participation.user_id, "participant")
        .where(Participation.joined.between(start, end)),
        event(Entry.occurred_at, Entry.user_id, "strategy").where(
            Entry.occurred_at.between(start, end), Entry.kind == "COPY_START",
            Entry.detail["origin"].astext == "strategy"),
        event(Trade.created_at, Trade.user_id, "order", filled=matched.c.last_fill >= Trade.created_at)
        .select_from(Trade).outerjoin(matched, (matched.c.uid == Trade.user_id)
                                     & (matched.c.root == cast(Trade.id, String)))
        .where(Trade.created_at.between(start, end), Trade.plan["parent_id"].astext.is_(None)),
        event(fills.c.ts, fills.c.uid, "fill", kind=fills.c.kind, fee=fills.c.fee,
              initial=first.c.uid.is_not(None)).select_from(fills)
        .outerjoin(first, (first.c.uid == fills.c.uid) & (first.c.ts == fills.c.ts)),
    ).subquery().c


def _aggregates(start, end):
    """Use one PostgreSQL statement so totals, UTC days and evidence agree."""
    e = _events(start, end)
    day = (e.ts // DAY) * DAY

    def users(predicate):
        return func.count(e.uid.distinct()).filter(predicate)

    def count(source):
        return func.count().filter(e.source == source)

    # GROUPING SETS keeps distinct account counts accurate at each level.
    # An automated fill alone does not count as interactive activity.
    return select(
        day.label("day"), e.kind,
        count("registration").label("registrations"),
        users(e.source.in_(("login", "order", "strategy", "participant"))).label("active"),
        users(e.source == "login").label("logins"),
        users(e.source == "participant").label("participants"),
        users(e.source == "strategy").label("strategy_users"),
        count("strategy").label("strategy_starts"),
        count("order").label("orders"), func.count().filter(e.filled).label("filled_orders"),
        users(e.initial).label("first_traders"), users(e.source == "fill").label("traders"),
        count("fill").label("fills"), func.coalesce(func.sum(e.fee), 0).label("fees"),
        func.count().filter((e.source == "fill") & e.fee.is_(None)).label("missing_fees"),
    ).group_by(func.grouping_sets(tuple_(day), tuple_(), tuple_(day, e.kind), tuple_(e.kind))).having(
        (func.grouping(e.kind) == 1) | e.kind.is_not(None)
    ).order_by(e.kind)


_COLUMNS = (
    "registrations", "traders", "fills", "fees", "participants", "active", "logins", "orders",
    "filled_orders", "strategy_users", "strategy_starts", "first_traders", "returning_traders", "missing_fees",
)


async def analytics(db, now: int, days: int) -> dict:
    start = (now // DAY - days + 1) * DAY
    empty = dict.fromkeys(_COLUMNS, 0) | {"fees": "0"}
    periods, evidence = {}, {}
    for row in (await db.execute(_aggregates(start, now))).mappings():
        if row.kind is not None:
            evidence.setdefault(row.day, []).append(dict(
                kind=row.kind, fills=row.fills, traders=row.traders, fees=number(row.fees),
                missing_fees=row.missing_fees,
            ))
        else:
            periods[row.day] = dict(row, returning_traders=row.traders - row.first_traders, fees=number(row.fees))

    def stats(day):
        values = periods.get(day, empty)
        return {key: values[key] for key in _COLUMNS}

    report = dict(days=days, start=start, as_of=now, totals=stats(None), fills_by_kind=evidence.get(None, []),
                  daily=[dict(day=day, **stats(day), fills_by_kind=evidence.get(day, []))
                         for day in range(start, now + 1, DAY)])
    # A deterministic identifier for this aggregate, not a permission token.
    # Detect backfilled rows even if the viewer's cutoff second is unchanged.
    payload = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    return dict(report, snapshot=hashlib.sha256(payload).hexdigest())


def analytics_csv(report):
    """Keep the original columns first. Only fixed, allowlisted headings."""
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    kinds = sorted(FILLS)
    fields = ("fills", "traders", "fees", "missing_fees")
    headings = ["fees_usdt" if key == "fees" else key for key in _COLUMNS]
    writer.writerow(["day_utc", *headings, "as_of_utc", "snapshot",
                     *(f"{kind}_{key}" for kind in kinds for key in fields)])
    cutoff = datetime.fromtimestamp(report["as_of"], UTC).isoformat()
    for row in [*report["daily"], dict(report["totals"], fills_by_kind=report["fills_by_kind"])]:
        day = datetime.fromtimestamp(row["day"], UTC).date().isoformat() if "day" in row else "TOTAL"
        evidence = {item["kind"]: item for item in row["fills_by_kind"]}
        writer.writerow([day, *(row[key] for key in _COLUMNS), cutoff, report["snapshot"],
                         *(evidence.get(kind, {}).get(key, 0) for kind in kinds for key in fields)])
    return "\ufeff" + buffer.getvalue()
