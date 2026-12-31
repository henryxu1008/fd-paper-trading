"""Operator terms for fixed-expiry contracts in the isolated trial."""

from sqlalchemy import BigInteger, CheckConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from .access import AdminAudit

DURATIONS = (120, 300, 600, 1200, 1800)
MAX_RETURN_BPS = 10_000
RETURN_KEY = "timed_return_bps"


class TimedOptionTerms(ExchangeBase):
    __tablename__ = "exchange_timed_option_terms"
    __table_args__ = (
        CheckConstraint("id = 1 AND revision >= 0 AND jsonb_typeof(rates) = 'object'", name="ck_timed_option_terms"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(BigInteger)
    rates: Mapped[dict] = mapped_column(JSONB)


def view(row: TimedOptionTerms) -> dict:
    return {"revision": row.revision, "durations": DURATIONS,
            "rates": {str(seconds): row.rates.get(str(seconds)) for seconds in DURATIONS}}


async def read(db) -> dict:
    return view(await db.get(TimedOptionTerms, 1))


async def lock_return(db, duration: int, reviewed_bps: int) -> int:
    if duration not in DURATIONS:
        raise APIError("invalid_duration", "Unsupported expiry")
    row = await db.scalar(select(TimedOptionTerms).with_for_update(read=True))
    rate = row.rates.get(str(duration))
    if rate is None or rate != reviewed_bps:
        raise APIError("option_terms_changed", "The selected expiry terms changed. Refresh and review the order.", 409)
    return rate


async def update(db, admin, revision: int, rates: dict[str, int | None]) -> dict:
    row = await db.get(TimedOptionTerms, 1, with_for_update=True)
    values = {seconds: rate for seconds, rate in rates.items() if rate is not None}
    if row.rates == values:
        return view(row)
    if row.revision != revision:
        raise APIError("option_terms_changed", "Option terms were edited. Refresh to see the current rates.", 409)
    previous = row.rates
    row.rates, row.revision = values, row.revision + 1
    db.add(AdminAudit(actor=admin.email, target="timed_options", action="timed_option_terms",
                      reason="updated_rates", intent={"previous": previous, "rates": values}))
    result = view(row)
    await db.commit()
    return result
