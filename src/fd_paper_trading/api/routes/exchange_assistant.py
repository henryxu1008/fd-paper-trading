"""Authenticated, stateless question answering. This endpoint has no execution capability."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...auth.dependencies import get_current_user
from ...paper_exchange.assistant import answer
from ...paper_exchange.assistant_intent import Assistant, normalize
from ...paper_exchange.service import Exchange
from ..errors import APIError
from .exchange_security import DB, Owner, private
from .paper_exchange import _Symbol

router = APIRouter(prefix="/exchange/assistant", tags=["local practice assistant"], dependencies=[Depends(private)])


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500, repr=False)
    symbol: _Symbol = "BTCUSDT"
    use_model: StrictBool = False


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
    exchange = Exchange(db, uid, state.exchange_clock, state.exchange_tape)
    return await answer(exchange, state.exchange_feed, text, payload.symbol, intent, engine)
