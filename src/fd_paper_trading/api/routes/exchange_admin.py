"""Narrow administrative surface for the local practice exchange only."""

import json
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST
from pydantic import Field, StrictInt
from sqlalchemy import func, select

from ...paper_exchange import acceptance, access, account_lifecycle, incidents, supervision
from ...paper_exchange.access import AdminAudit, Login
from ...paper_exchange.models import Wallet
from ...paper_exchange.governance import clear_assignment
from ...paper_exchange.operations import AuditFilters, AuditPage, audit_change, audit_csv, overview, record_export
from ...paper_exchange.permissions import Assignment, managed_account
from ...paper_exchange.rules import number
from ...paper_exchange.service import Exchange
from ...paper_exchange.strategies import withdraw_all
from ...persistence.models import User
from ..errors import APIError
from .exchange_governance import Approval, allow, router as governance
from .exchange_security import DB, private
from .exchange_workspace import export_slot
from .paper_exchange import _Money

router = APIRouter(prefix="/exchange/admin", tags=["local administration"], dependencies=[Depends(private)])
router.include_router(governance)
PAGE_SIZE = 25


Admin = Annotated[User, allow("users")]
Moderator = Annotated[User, allow("moderation")]
Monitor = Annotated[User, allow("runtime")]
MetricsExporter = Annotated[User, allow("metrics_export")]
Responder = Annotated[User, allow("incident_manage")]
Auditor = Annotated[User, allow("audit")]
Exporter = Annotated[User, allow("audit_export")]


class Operation(Approval):
    action: Literal["disable", "enable", "revoke", "credit", "debit"]
    amount: _Money | None = None


@router.get("/users")
async def directory(
    request: Request, db: DB, admin: Admin, q: str = Query("", max_length=320),
    offset: int = Query(0, ge=0, le=2**31 - 1),
) -> dict:
    match = User.email.icontains(q.strip(), autoescape=True)
    if getattr(request.app.state, "trial", None):
        from ...paper_exchange.trial_models import retired

        match &= ~retired(User.id)
    total, active = (await db.execute(select(
        func.count(User.id), func.count(User.id).filter(User.is_active),
    ).where(match))).one()
    sessions = select(func.count(Login.id)).where(
        Login.user_id == User.id, *access.live(request.app.state.exchange_instance),
    ).scalar_subquery()
    page = await db.execute(select(
        User.id, User.email, User.is_active, User.is_admin, User.created_at,
        Wallet.available, Wallet.funding, sessions.label("sessions"), Assignment.role,
    ).outerjoin(Wallet, Wallet.user_id == User.id).outerjoin(Assignment, Assignment.user_id == User.id).where(match)
        .order_by(User.created_at.desc(), User.id).offset(offset).limit(PAGE_SIZE))
    return {
        "total": total, "active": active, "next": offset + PAGE_SIZE if total > offset + PAGE_SIZE else None,
        "users": [{"id": str(row.id), "email": row.email, "is_active": row.is_active, "is_admin": row.is_admin,
                   "role": "admin" if row.is_admin else row.role or "member",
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
    target = await managed_account(db, user_id)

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
    if data.action == "disable":
        removed_role = await clear_assignment(db, admin, target, data.reason)
        await account_lifecycle.revoke_all(db, target.id, clear_recovery=removed_role)
        await withdraw_all(db, target.id)
    elif data.action == "revoke":
        await account_lifecycle.revoke_all(db, target.id)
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
async def monitor(db: DB, admin: Monitor, request: Request) -> dict:
    state = request.app.state
    page = await overview(db, state)
    page["acceptance"] = await acceptance.current(state.db.exchange_source, access.now())
    if state.order_window:
        page["order_window"] = state.order_window.status()
    return page


@router.get("/capacity.json", response_class=Response, dependencies=[Depends(export_slot)])
async def capacity(db: DB, admin: MetricsExporter, request: Request) -> Response:
    window = request.app.state.order_window
    observation = window.observation() if window else None
    if not observation:
        raise APIError("conflict", "No completed order observation", 409)
    body = json.dumps(observation, sort_keys=True).encode()
    await record_export(db, admin, "capacity_export", "capacity.json", {"snapshot": sha256(body).hexdigest()})
    return Response(body, media_type="application/json", headers={"Cache-Control": "no-store"})


class Incident(Approval):
    code: str = Field(pattern=r"^[a-z][a-z_]{0,39}$")
    operation: Literal["acknowledge", "handle", "verify"]
    revision: StrictInt = Field(ge=0, le=2**63 - 1)


@router.post("/incidents")
async def respond(data: Incident, request: Request, db: DB, admin: Responder) -> dict:
    await access.confirm(request, admin, data.password)
    return await incidents.transition(db, request.app.state, admin, data)


@router.get("/metrics", response_class=Response, dependencies=[Depends(export_slot)])
async def metrics(db: DB, admin: MetricsExporter, request: Request) -> Response:
    state = request.app.state
    snapshot = await incidents.snapshot(db, state)
    body = state.telemetry.export(snapshot)
    await record_export(db, admin, "metrics_export", "metrics.prom", {"snapshot": sha256(body).hexdigest()})
    return Response(body, headers={
        "Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store",
    })


@router.get("/traces")
async def traces(db: DB, admin: Monitor, request: Request,
                 trace_id: Annotated[str | None, Query(pattern="^[0-9a-f]{32}$")] = None) -> dict:
    spans = list(request.app.state.telemetry.recent.rows)
    if external := await supervision.latest_trace(db):
        spans.append(external)
        spans.sort(key=lambda s: s["at"], reverse=True)
    return {"items": [s for s in spans if not trace_id or s["trace"] == trace_id][:50]}


@router.get("/audit.csv", dependencies=[Depends(export_slot)])
async def download_audit(db: DB, admin: Exporter, filters: Annotated[AuditFilters, Query()]) -> Response:
    body = await audit_csv(db, filters)
    await record_export(db, admin, "audit_export", "audit.csv", filters.model_dump(mode="json", exclude={"q"}))
    return Response(body, media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="fd-paper-audit.csv"', "Cache-Control": "no-store",
    })


@router.get("/audit")
async def audit_page(db: DB, admin: Auditor, filters: Annotated[AuditPage, Query()]) -> dict:
    query = filters.statement()
    if filters.before is not None:
        query = query.where(AdminAudit.id < filters.before)
    rows = (await db.scalars(query.limit(PAGE_SIZE + 1))).all()
    return {
        "items": [{"id": r.id, "actor": r.actor, "target": r.target, "action": r.action, "reason": r.reason,
                   "amount": number(r.amount) if r.amount is not None else None, "time": r.time,
                   "change": audit_change(r)}
                  for r in rows[:PAGE_SIZE]],
        "before": rows[PAGE_SIZE - 1].id if len(rows) > PAGE_SIZE else None,
    }
