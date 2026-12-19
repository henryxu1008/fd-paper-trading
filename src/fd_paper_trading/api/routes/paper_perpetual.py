"""Local-only BTC/USDT exercise. The client sends intent, never execution prices."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StrictInt, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...paper_perpetual.service import PaperPerpetual
from ...persistence.models import User

router = APIRouter(prefix="/accounts/{account_id}/paper-perpetual", tags=["local paper perpetual"])

_RequestKey = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")]
_Quantity = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:0|[1-9][0-9]?)(?:\.[0-9]{1,6})?$")]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: _RequestKey


class Open(Command):
    side: Literal["LONG", "SHORT"]
    quantity: _Quantity
    leverage: StrictInt


class Close(Command):
    position_id: UUID


class Scenario(Command):
    scenario: Literal["RESET", "UP", "DOWN"]


def _exercise(
    account_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> PaperPerpetual:
    return PaperPerpetual(session, user.id, account_id, clock=request.app.state.paper_market_clock)


@router.get("")
async def snapshot(exercise: PaperPerpetual = Depends(_exercise)) -> dict:
    return await exercise.snapshot()


@router.post("/open")
async def open_position(payload: Open, exercise: PaperPerpetual = Depends(_exercise)) -> dict:
    return await exercise.apply(payload.client_request_id, "open", {
        "side": payload.side,
        "quantity": format(Decimal(payload.quantity).quantize(Decimal("0.000001")), "f"),
        "leverage": payload.leverage,
    })


@router.post("/close")
async def close_position(payload: Close, exercise: PaperPerpetual = Depends(_exercise)) -> dict:
    return await exercise.apply(payload.client_request_id, "close", {"position_id": str(payload.position_id)})


@router.post("/scenario")
async def set_scenario(payload: Scenario, exercise: PaperPerpetual = Depends(_exercise)) -> dict:
    return await exercise.apply(payload.client_request_id, "scenario", {"scenario": payload.scenario})
