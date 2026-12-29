"""SQL predicates shared by strategy, publisher and follower ledger projections."""
from sqlalchemy import Numeric, String, case, cast, literal

from .ledger_facts import CASH_PATTERN, COPY_FILLS
from .models import CopyPlan, Entry

# A depth-weighted execution price can have more digits than a limit price.
PRICE_PATTERN = r"^[0-9]{1,22}([.][0-9]{1,110})?$"


def numeric_fact(key: str, pattern: str = CASH_PATTERN):
    raw = Entry.detail[key].astext
    return case((raw.regexp_match(pattern), cast(raw, Numeric)))


def paper_fills(plan, origin: str = "strategy"):
    # Keep the JSON key constant even on generic prepared plans so PostgreSQL
    # can use the (user_id, detail->>'copy_id', sequence) partial index.
    d = Entry.detail
    plan_id = d[literal("copy_id", literal_execute=True)].astext
    expected = cast(plan.id, String) if plan is CopyPlan else str(plan.id)
    return (
        Entry.user_id == plan.user_id, Entry.kind.in_(COPY_FILLS), Entry.trade_id.is_(None),
        plan_id == expected, d["symbol"].astext == plan.symbol,
        d["origin"].astext == origin, d["product"].astext == "spot",
    )
