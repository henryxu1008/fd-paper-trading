"""Authenticated, stateless question answering. This endpoint has no execution capability."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import text as sql

from ...auth.dependencies import get_current_user
from ...paper_exchange.assistant import ReadView, answer
from ...paper_exchange.assistant_intent import Assistant, normalize
from ..errors import APIError
from .exchange_security import DB, Owner, private
from .paper_exchange import _Symbol

router = APIRouter(prefix="/exchange/assistant", tags=["local practice assistant"], dependencies=[Depends(private)])


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500, repr=False)
    symbol: _Symbol = "BTCUSDT"
    use_model: StrictBool = False
    order_id: str | None = Field(
        default=None, pattern=r"^(?:copy-[1-9][0-9]{0,18}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$",
    )
    plan_id: UUID | None = None

    @model_validator(mode="after")
    def one_reference(self):
        if self.order_id and self.plan_id:
            raise ValueError("Select an order or a strategy, not both")
        return self


@router.get("")
async def capabilities(request: Request, owner: Owner) -> dict:
    return {"model_available": bool(request.app.state.exchange_assistant.model)}


@router.post("")
async def ask(payload: Question, request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    assistant: Assistant = state.exchange_assistant
    uid = owner.id
    # Inference never occupies a DB connection or an account lock. The worker
    # only sees the question, even if a disconnect leaves the task running.
    await db.rollback()
    text = normalize(payload.question)
    intent, engine = await assistant.submit(uid, assistant.classify, text, payload.use_model)
    # The interactive session may have been revoked while a model was loading.
    await get_current_user(request, db)
    if state.exchange_runtime.scheduler and not state.exchange_runtime.leader:
        raise APIError("unavailable", "Scheduler unavailable", 503)
    # Session checks may touch login activity. Only after they finish, start a
    # single read-only snapshot shared by every projection and comparison.
    await db.rollback()
    await db.execute(sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    view = ReadView(db, uid, state.exchange_clock(), state.exchange_tape)
    return await answer(view, state.exchange_feed, text, payload.symbol, intent, engine,
                        order_id=payload.order_id and payload.order_id.lower(), plan_id=payload.plan_id)
