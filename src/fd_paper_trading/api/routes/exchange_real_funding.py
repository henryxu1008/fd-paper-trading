"""TRON mainnet USDT funding requests. Runtime stays closed without an adapter."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy import select

from ...paper_exchange import access, permissions, privacy_support, real_funding as funding
from ...persistence.models import User
from ..errors import APIError
from .exchange_security import DB, Owner, Verify, private
from .exchange_trial import Administrator
from .paper_exchange import Command

router = APIRouter(tags=["Real USDT funding"], dependencies=[Depends(private)])
CUSTOMER = "/exchange/funding/real"
ADMIN = "/exchange/admin/funding/real"
PAGE_SIZE = 25
DEPOSIT_SUBJECT = "USDT · 充值咨询"


class OpenDeposit(Command, Verify):
    ticket: int = Field(strict=True, ge=1, le=2**31 - 1)
    amount: str = Field(pattern=funding.AMOUNT_PATTERN)


class Withdrawal(Command):
    amount: str = Field(pattern=funding.AMOUNT_PATTERN)
    destination: str = Field(min_length=34, max_length=34)


class Decision(Verify):
    decision: Literal["approved", "rejected"]
    reason: str = Field(min_length=1, max_length=160)


class Reconcile(Verify):
    tx_id: str = Field(pattern=funding.TX_PATTERN)
    log_index: int = Field(strict=True, ge=0, le=2**31 - 1)


def enabled(request: Request) -> bool:
    state = request.app.state
    return state.real_funding_open and funding.configured(state.real_custody)


def adapter(request: Request) -> funding.Custody:
    if not enabled(request):
        raise APIError("real_funding_closed", "Real USDT funding is unavailable", 404)
    return request.app.state.real_custody


def receipt(row, proof):
    return {**funding.view(row), "tx_id": proof.tx_id if proof else None,
            "log_index": proof.log_index if proof else None}


@router.get(CUSTOMER)
async def overview(db: DB, user: Owner, request: Request) -> dict:
    if not enabled(request):
        return {"enabled": False, "trading": False}
    account = await db.get(funding.Account, user.id)
    rows = (await db.execute(select(funding.Request, funding.Proof).outerjoin(funding.Proof).where(
        funding.Request.user_id == user.id, funding.Request.kind.in_(("deposit", "withdrawal")),
    ).order_by(funding.Request.created_at.desc(), funding.Request.id).limit(PAGE_SIZE))).all()
    return {"enabled": True, "trading": False, "network": funding.NETWORK,
            "available": funding.amount(account.available if account else 0),
            "held": funding.amount(account.held if account else 0), "items": [receipt(row, proof) for row, proof in rows]}


@router.get(ADMIN)
async def queue(db: DB, admin: Administrator, request: Request,
                offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0) -> dict:
    if not enabled(request):
        return {"enabled": False, "trading": False}
    rows = (await db.execute(select(funding.Request, User.email, funding.Proof)
            .join(User, funding.Request.user_id == User.id).outerjoin(funding.Proof, funding.Proof.request_id == funding.Request.id)
            .where(funding.Request.kind.in_(("deposit", "withdrawal")))
            .order_by(funding.Request.created_at.desc(), funding.Request.id).offset(offset).limit(PAGE_SIZE + 1))).all()
    return {"enabled": True, "trading": False, "network": funding.NETWORK, "items": [
        {**receipt(row, proof), "email": email} for row, email, proof in rows[:PAGE_SIZE]
    ], "next": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None}


@router.post(ADMIN + "/deposits")
async def open_deposit(data: OpenDeposit, db: DB, admin: Administrator, request: Request) -> dict:
    custody = adapter(request)
    await access.confirm(request, admin, data.current_password)
    if not await privacy_support.installed(db):
        raise APIError("not_found", "Deposit support conversation not found", 404)
    ticket = privacy_support.ticket.c
    sender = await db.scalar(select(ticket.submitter_email).where(
        ticket.id == data.ticket, ticket.title == DEPOSIT_SUBJECT, ticket.status != privacy_support.CLOSED,
    ))
    if sender is None or not sender.endswith("@paper.invalid"):
        raise APIError("not_found", "Active deposit support conversation not found", 404)
    user = await permissions.managed_account(db, UUID(sender.split("@", 1)[0]))
    return await funding.start_deposit(db, user, custody, data.request_id, funding.amount_atomic(data.amount), data.ticket)


@router.post(CUSTOMER + "/withdrawals")
async def withdraw(data: Withdrawal, db: DB, user: Owner, request: Request) -> dict:
    custody = adapter(request)
    access.limit(request, user.id)
    return await funding.request_withdrawal(db, user, custody, data.request_id,
                                           funding.amount_atomic(data.amount), data.destination)


@router.post(ADMIN + "/withdrawals/{ident}/review")
async def review(ident: UUID, data: Decision, db: DB, admin: Administrator, request: Request) -> dict:
    custody = adapter(request)
    await access.confirm(request, admin, data.current_password)
    if not data.reason.strip():
        raise APIError("validation_error", "Enter a review reason", 422)
    return await funding.review_withdrawal(db, admin, custody, ident, data.decision, data.reason.strip())


@router.post(ADMIN + "/{kind}/{ident}/reconcile")
async def reconcile(kind: Literal["deposit", "withdrawal"], ident: UUID, data: Reconcile,
                    db: DB, admin: Administrator, request: Request) -> dict:
    custody = adapter(request)
    await access.confirm(request, admin, data.current_password)
    return await funding.confirm_transfer(db, admin, custody, ident, kind, data.tx_id, data.log_index)
