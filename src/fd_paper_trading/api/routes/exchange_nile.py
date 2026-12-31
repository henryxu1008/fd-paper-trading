"""Session-only TRON Nile funding, review and reconciliation."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...paper_exchange import access, nile_funding, nile_withdrawals, tron_nile
from ..errors import APIError
from .exchange_security import DB, Owner, private
from .exchange_trial import Administrator

router = APIRouter(tags=["TRON Nile sandbox"], dependencies=[Depends(private)])
CUSTOMER = "/exchange/funding/nile"
ADMIN = "/exchange/admin/funding/nile"
WITHDRAW = CUSTOMER + "/withdrawals"
REVIEW = ADMIN + "/withdrawals"
TX_ID = r"^[0-9a-fA-F]{64}$"


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    tx_id: str = Field(pattern=TX_ID)


class WithdrawalApplication(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    destination: str = Field(min_length=34, max_length=34)
    amount: str = Field(pattern=r"^(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,6})?$")


class WithdrawalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["approved", "rejected"]
    reason: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def require_rejection_reason(self):
        if self.decision == "rejected" and self.reason is None:
            raise ValueError("A rejection reason is required")
        return self


def configured(request: Request) -> tron_nile.NileSettings:
    settings = request.app.state.funding_nile
    if settings is None:
        raise APIError("nile_disabled", "The TRON Nile sandbox is unavailable", 404)
    return settings


@router.get(CUSTOMER)
async def overview(db: DB, user: Owner, request: Request) -> dict:
    return await nile_funding.overview(db, user, request.app.state.funding_nile)


@router.post(CUSTOMER + "/address")
async def address(db: DB, user: Owner, request: Request) -> dict:
    access.limit(request, user.id)
    return await nile_funding.allocate(db, user, configured(request))


@router.post(CUSTOMER + "/claims")
async def claim(data: Claim, db: DB, user: Owner, request: Request) -> dict:
    access.limit(request, user.id)
    return await nile_funding.record(db, user, configured(request), data.tx_id.lower())


def payout_configured(request: Request) -> tron_nile.NileSettings:
    settings = configured(request)
    if settings.payout_address is None:
        raise APIError("nile_disabled", "Nile test withdrawals are unavailable", 404)
    return settings


@router.get(WITHDRAW)
async def withdrawals(db: DB, user: Owner, request: Request) -> dict:
    return await nile_withdrawals.overview(db, user, request.app.state.funding_nile)


@router.post(WITHDRAW)
async def apply_for_withdrawal(data: WithdrawalApplication, db: DB, user: Owner, request: Request) -> dict:
    access.limit(request, user.id)
    return await nile_withdrawals.submit(db, user, payout_configured(request), data.request_id, data.destination, data.amount)


@router.get(REVIEW)
async def withdrawal_queue(db: DB, admin: Administrator, request: Request,
                           state: Literal["pending", "approved", "rejected", "confirming", "failed", "mismatch", "paid"] | None = None,
                           offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0) -> dict:
    return await nile_withdrawals.queue(db, admin, request.app.state.funding_nile, state, offset)


@router.post(REVIEW + "/{ident}/review")
async def review_withdrawal(ident: UUID, data: WithdrawalDecision, db: DB, admin: Administrator, request: Request) -> dict:
    access.limit(request, admin.id)
    return await nile_withdrawals.review(db, admin, payout_configured(request), ident, data.decision, data.reason)


@router.post(REVIEW + "/{ident}/payout")
async def confirm_payout(ident: UUID, data: Claim, db: DB, admin: Administrator, request: Request) -> dict:
    access.limit(request, admin.id)
    return await nile_withdrawals.settle(db, admin, payout_configured(request), ident, data.tx_id.lower())


@router.get(ADMIN)
async def admin_page(db: DB, admin: Administrator, request: Request,
                     offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0) -> dict:
    if request.app.state.funding_nile is None:
        return {"enabled": False}
    return await nile_funding.admin_view(db, offset)


@router.get(ADMIN + "/{user_id}/{tx_id}")
async def reconcile(user_id: UUID, tx_id: Annotated[str, Path(pattern=TX_ID)],
                    db: DB, admin: Administrator, request: Request) -> dict:
    access.limit(request, admin.id)
    return await nile_funding.reconcile(db, user_id, tx_id.lower(), configured(request))
