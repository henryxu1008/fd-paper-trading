"""Authenticated, stateless question answering. This endpoint has no execution capability."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from ...auth.dependencies import get_current_user
from ...paper_exchange import access
from ...paper_exchange.assistant import answer
from ...paper_exchange.assistant_intent import Assistant, normalize
from ...paper_exchange.account_context import ReadView
from ..errors import APIError
from .exchange_security import DB, Owner, private
from .paper_exchange import _OrderId, _Symbol

router = APIRouter(prefix="/exchange/assistant", tags=["local practice assistant"], dependencies=[Depends(private)])


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500, repr=False)
    symbol: _Symbol = "BTCUSDT"
    use_model: StrictBool = False
    order_id: _OrderId | None = None
    plan_id: UUID | None = None
    compare_ids: tuple[UUID, UUID] | None = None

    @model_validator(mode="after")
    def one_reference(self):
        if sum(bool(ref) for ref in (self.order_id, self.plan_id, self.compare_ids)) > 1:
            raise ValueError("Choose a single reference or a comparison")
        if self.compare_ids and self.compare_ids[0] == self.compare_ids[1]:
            raise ValueError("Choose two different strategies")
        return self


@router.get("")
async def capabilities(request: Request, owner: Owner) -> dict:
    return {"model_available": bool(request.app.state.exchange_assistant.model)}


@router.post("")
async def ask(payload: Question, request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    assistant: Assistant = state.exchange_assistant
    uid, sid = owner.id, request.state.exchange_session_id
    # Inference never occupies a DB connection or an account lock. The worker
    # only sees the question, even if a disconnect leaves the task running.
    await db.rollback()
    text = normalize(payload.question)

    async def analyze():
        intent, engine = await assistant.classify(text, payload.use_model)
        # The job can outlive an HTTP connection. Own the read transaction
        # inside the bounded task, including projection and session recheck.
        async with state.db.session_factory() as session:
            await get_current_user(request, session)
            view = await ReadView.snapshot(session, uid, state.exchange_clock, state.exchange_tape)
            if not await access.valid(session, state.exchange_instance, uid, sid):
                raise APIError("unauthorized", "Session expired", 401)
            if state.exchange_runtime.scheduler and not state.exchange_runtime.leader:
                raise APIError("unavailable", "Scheduler unavailable", 503)
            return await answer(view, state.exchange_feed, text, payload.symbol, intent, engine,
                                order_id=payload.order_id and payload.order_id.lower(), plan_id=payload.plan_id,
                                compare_ids=payload.compare_ids)

    return await assistant.submit(uid, analyze)
