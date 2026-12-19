"""Narrow administrative surface for the local practice exchange only."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST
from pydantic import Field, StringConstraints
from sqlalchemy import func, select

from ...paper_exchange import access
from ...paper_exchange.access import AdminAudit, Login
from ...paper_exchange.models import Wallet
from ...paper_exchange.operations import AuditFilters, AuditPage, audit_csv, overview
from ...paper_exchange.rules import number
from ...paper_exchange.service import Exchange
from ...paper_exchange.strategies import withdraw_all
from ...persistence.models import User
from ..errors import APIError
from .exchange_security import DB, Principal, private
from .paper_exchange import Command, _Money

router = APIRouter(prefix="/exchange/admin", tags=["local administration"], dependencies=[Depends(private)])
PAGE_SIZE = 25


async def administrator(request: Request, db: DB, user: Principal) -> User:
    return await access.interactive(db, user, request, admin=True)


Admin = Annotated[User, Depends(administrator)]


class Operation(Command):
    action: Literal["disable", "enable", "revoke", "credit", "debit"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]
    password: str = Field(min_length=1, max_length=128)
    amount: _Money | None = None


@router.get("/users")
async def directory(
    request: Request, db: DB, admin: Admin, q: str = Query("", max_length=320),
    offset: int = Query(0, ge=0, le=2**31 - 1),
) -> dict:
    match = User.email.icontains(q.strip(), autoescape=True)
    total, active = (await db.execute(select(
        func.count(User.id), func.count(User.id).filter(User.is_active),
    ).where(match))).one()
    sessions = select(func.count(Login.id)).where(
        Login.user_id == User.id, *access.live(request.app.state.exchange_instance),
    ).scalar_subquery()
    page = await db.execute(select(
        User.id, User.email, User.is_active, User.is_admin, User.created_at,
        Wallet.available, Wallet.funding, sessions.label("sessions"),
    ).outerjoin(Wallet, Wallet.user_id == User.id).where(match)
        .order_by(User.created_at.desc(), User.id).offset(offset).limit(PAGE_SIZE))
    return {
        "total": total, "active": active, "next": offset + PAGE_SIZE if total > offset + PAGE_SIZE else None,
        "users": [{"id": str(row.id), "email": row.email, "is_active": row.is_active, "is_admin": row.is_admin,
                   "created_at": int(row.created_at.timestamp()), "sessions": row.sessions,
                   "available": number(row.available) if row.available is not None else None,
                   "funding": number(row.funding) if row.funding is not None else None} for row in page],
    }


@router.post("/users/{user_id}")
async def manage(user_id: UUID, data: Operation, request: Request, db: DB, admin: Admin) -> dict:
    await access.confirm(request, admin, data.password)
    money = data.action in ("credit", "debit")
    amount = Decimal(data.amount) if data.amount is not None else None
    if money != (amount is not None) or (amount is not None and not 0 < amount <= 1_000_000):
        raise APIError("invalid_adjustment", "Check the adjustment amount")
    # Reject other operators before taking a second user lock. Check again under it.
    if await db.scalar(select(User.is_admin).where(User.id == user_id)):
        raise APIError("protected_admin", "Administrator accounts are protected", 403)
    target = await access.locked_user(db, user_id)
    if not target:
        raise APIError("not_found", "Account not found", 404)
    if target.is_admin:
        raise APIError("protected_admin", "Administrator accounts are protected", 403)

    previous = await db.scalar(select(AdminAudit).where(
        AdminAudit.actor == admin.email, AdminAudit.request_id == data.request_id
    ))
    if previous:
        if (previous.target, previous.action, previous.amount, previous.reason) != (
            target.email, data.action, amount, data.reason,
        ):
            raise APIError("conflict", "Request already used for a different operation", 409)
        return {"replayed": True, "id": previous.id}

    if data.action in ("disable", "enable"):
        active = data.action == "enable"
        if active == target.is_active:
            raise APIError("account_changed", "Account status has changed", 409)
        target.is_active = active
    if data.action in ("disable", "revoke"):
        await access.revoke_all(db, target.id)
    if data.action == "disable":
        await withdraw_all(db, target.id)
    if money:
        state = request.app.state
        exchange = Exchange(db, target.id, state.exchange_clock, state.exchange_tape)
        await exchange.adjust_funding(data.action, data.amount, data.request_id)
    audit = AdminAudit(actor=admin.email, target=target.email, request_id=data.request_id,
                       action=data.action, amount=amount, reason=data.reason)
    db.add(audit)
    await db.commit()
    return {"replayed": False, "id": audit.id}


@router.get("/overview")
async def monitor(db: DB, admin: Admin, request: Request) -> dict:
    return await overview(db, request.app.state)


@router.get("/metrics", response_class=Response)
async def metrics(admin: Admin, request: Request) -> Response:
    state = request.app.state
    return Response(state.telemetry.export(state.exchange_runtime.snapshot()), headers={
        "Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store",
    })


@router.get("/traces")
async def traces(admin: Admin, request: Request,
                 trace_id: Annotated[str | None, Query(pattern="^[0-9a-f]{32}$")] = None) -> dict:
    spans = request.app.state.telemetry.recent.rows
    return {"items": [s for s in spans if not trace_id or s["trace"] == trace_id][:50]}


@router.get("/audit.csv")
async def download_audit(db: DB, admin: Admin, filters: Annotated[AuditFilters, Query()]) -> Response:
    return Response(await audit_csv(db, filters), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="fd-paper-audit.csv"', "Cache-Control": "no-store",
    })


@router.get("/audit")
async def audit_page(db: DB, admin: Admin, filters: Annotated[AuditPage, Query()]) -> dict:
    query = filters.statement()
    if filters.before is not None:
        query = query.where(AdminAudit.id < filters.before)
    rows = (await db.scalars(query.limit(PAGE_SIZE + 1))).all()
    return {
        "items": [{"id": r.id, "actor": r.actor, "target": r.target, "action": r.action, "reason": r.reason,
                   "amount": number(r.amount) if r.amount is not None else None, "time": r.time}
                  for r in rows[:PAGE_SIZE]],
        "before": rows[PAGE_SIZE - 1].id if len(rows) > PAGE_SIZE else None,
    }
