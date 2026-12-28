"""Private read models for local practice-account reconciliation."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy import select

from ...paper_exchange.accounting import Accounting, statements
from ...paper_exchange.models import Entry, Trade
from ...paper_exchange.ledger_projection import entry_record, realized_amount
from ..errors import APIError
from .exchange_security import private
from .exchange_strategies import Venue

router = APIRouter(prefix="/exchange/accounting", tags=["local accounting"], dependencies=[Depends(private)])


async def _accounting(exchange: Venue, request: Request) -> Accounting:
    # Do not occupy an authentication DB connection while waiting for a review slot.
    await exchange.session.rollback()
    return request.app.state.exchange_accounting


Service = Annotated[Accounting, Depends(_accounting)]


@router.get("")
async def report(exchange: Venue, accounting: Service) -> dict:
    return await accounting.report(exchange.user_id)


@router.post("/reconcile")
async def reconcile(exchange: Venue, accounting: Service) -> dict:
    return await accounting.report(exchange.user_id, force=True)


@router.get("/days")
async def days(exchange: Venue, before: date | None = None) -> dict:
    return {"days": await statements(exchange.session, exchange.user_id, exchange.clock(), before)}


@router.get("/entries/{sequence}")
async def entry(exchange: Venue, sequence: Annotated[int, Path(ge=1, le=2**63 - 1)]) -> dict:
    query = (select(Entry, Trade, realized_amount())
             .outerjoin(Trade, (Entry.user_id == Trade.user_id) & (Entry.trade_id == Trade.id))
             .where(Entry.user_id == exchange.user_id, Entry.sequence == sequence))
    pair = (await exchange.session.execute(query)).one_or_none()
    if not pair:
        raise APIError("not_found", "Ledger entry not found", 404)
    return entry_record(*pair)
