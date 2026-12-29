"""Customer and operator views over the same private django-helpdesk conversations."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field, StringConstraints

from ...paper_exchange import helpdesk, helpdesk_trial
from ...paper_exchange.permissions import require
from ..errors import APIError
from .exchange_security import DB, Owner, private
from .paper_exchange import Command, _limit_orders
from .trial_fields import Batch

router = APIRouter(prefix="/exchange/support", tags=["local support"], dependencies=[Depends(private)])
TicketId = Annotated[int, Path(ge=1, le=2**31 - 1)]
MessageId = Annotated[int | None, Query(ge=1, le=2**31 - 1)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]*$")]
Category = Literal["trading", "account", "assets", "other", "onboarding", "bug", "suggestion"]


class Question(Command):
    category: Category
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]*$")]
    text: Message


class Reply(Command):
    action: Literal["assign", "unassign", "reply", "resolve", "close", "reopen", "followup", "rate"]
    text: Message | None = None
    assignee_id: UUID | None = None
    rating: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None


async def handle(request, db, user, staff, *, payload=None, category=None, batch=None, **kwargs):
    if staff:
        await require(db, user, "support")
    desk = None
    if getattr(request.app.state, "trial", None):
        desk = await helpdesk_trial.scope(db, user, staff, payload, batch)
    elif (batch is not None or category in helpdesk_trial.EXTRA_QUEUES
          or payload and (payload.get("category") in helpdesk_trial.EXTRA_QUEUES or "assignee_id" in payload
                          or payload.get("action") in {"unassign", "followup", "rate"})):
        raise APIError("validation_error", "Available only for trial feedback", 422)
    result = await helpdesk.dispatch(db.get_bind().url, user.id, staff, payload=payload, desk=desk,
                                     category=category, batch=batch, **kwargs)
    if desk and desk.admin and "items" in result:
        result["agents"] = await helpdesk_trial.agents(db)
    return result


@router.get("")
async def threads(request: Request, db: DB, user: Owner, staff: bool = False,
                  view: Literal["all", "open", "done", "mine"] = "all",
                  offset: int = Query(0, ge=0, le=2**31 - 1), category: Category | None = None,
                  batch: Batch | None = None) -> dict:
    return await handle(request, db, user, staff, view=view, offset=offset, category=category, batch=batch)


@router.post("", dependencies=[Depends(_limit_orders)])
async def ask(data: Question, request: Request, db: DB, user: Owner) -> dict:
    return await handle(request, db, user, False, payload=data.model_dump())


@router.get("/{ticket_id}")
async def conversation(ticket_id: TicketId, request: Request, db: DB, user: Owner, staff: bool = False,
                       before: MessageId = None, after: MessageId = None) -> dict:
    """Return up to 50 messages in chronological order. Cursors are exclusive.

    By default read the latest page. 'more' means older messages remain unless
    polling with 'after', in which case it indicates another page of updates.
    """
    if before is not None and after is not None:
        raise APIError("validation_error", "Specify only one message cursor", 422)
    return await handle(request, db, user, staff, ticket_id=ticket_id, before=before, after=after)


@router.post("/{ticket_id}", dependencies=[Depends(_limit_orders)])
async def reply(ticket_id: TicketId, data: Reply, request: Request, db: DB, user: Owner, staff: bool = False,
                after: MessageId = None) -> dict:
    if data.action not in ("reply", "resolve", "followup", "rate") and data.text:
        raise APIError("validation_error", "This action has no message")
    if data.assignee_id is not None and data.action != "assign":
        raise APIError("validation_error", "Only assignment accepts an agent", 422)
    if (data.action == "rate") != (data.rating is not None):
        raise APIError("validation_error", "Only ratings require a score", 422)
    return await handle(request, db, user, staff, ticket_id=ticket_id, after=after,
                        payload=data.model_dump(exclude_none=True))
