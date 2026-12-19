"""Local customer and operator views over the same django-helpdesk conversations."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import StringConstraints

from ...paper_exchange.helpdesk import dispatch
from ...paper_exchange.permissions import require
from ..errors import APIError
from .exchange_security import DB, Owner, private
from .paper_exchange import Command, _limit_orders

router = APIRouter(prefix="/exchange/support", tags=["local support"], dependencies=[Depends(private)])
TicketId = Annotated[int, Path(ge=1, le=2**31 - 1)]
MessageId = Annotated[int | None, Query(ge=1, le=2**31 - 1)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]*$")]


class Question(Command):
    category: Literal["trading", "account", "assets", "other"]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]*$")]
    text: Message


class Reply(Command):
    action: Literal["assign", "reply", "resolve", "close", "reopen"]
    text: Message | None = None


async def handle(db, user, staff, **kwargs):
    if staff:
        await require(db, user, "support")
    return await dispatch(db.get_bind().url, user.id, staff, **kwargs)


@router.get("")
async def threads(db: DB, user: Owner, staff: bool = False,
                  view: Literal["all", "open", "done", "mine"] = "all",
                  offset: int = Query(0, ge=0, le=2**31 - 1)) -> dict:
    return await handle(db, user, staff, view=view, offset=offset)


@router.post("", dependencies=[Depends(_limit_orders)])
async def ask(data: Question, db: DB, user: Owner) -> dict:
    return await handle(db, user, False, payload=data.model_dump())


@router.get("/{ticket_id}")
async def conversation(ticket_id: TicketId, db: DB, user: Owner, staff: bool = False,
                       before: MessageId = None, after: MessageId = None) -> dict:
    """Return up to 50 messages in chronological order. Cursors are exclusive.

    By default read the latest page. 'more' means older messages remain unless
    polling with 'after', in which case it indicates another page of updates.
    """
    if before is not None and after is not None:
        raise APIError("validation_error", "Specify only one message cursor", 422)
    return await handle(db, user, staff, ticket_id=ticket_id, before=before, after=after)


@router.post("/{ticket_id}", dependencies=[Depends(_limit_orders)])
async def reply(ticket_id: TicketId, data: Reply, db: DB, user: Owner, staff: bool = False,
                after: MessageId = None) -> dict:
    if data.action not in ("reply", "resolve") and data.text:
        raise APIError("validation_error", "This action has no message")
    return await handle(db, user, staff, ticket_id=ticket_id, after=after, payload=data.model_dump(exclude_none=True))
