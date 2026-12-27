"""Account-owner access to operator-bound external accounts. No developer keys or paper routes."""
from contextlib import contextmanager
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field, StrictBool

from ...paper_exchange import access, vault_runtime, venue_accounts, venue_control as control, venue_orders, venue_plans
from ...paper_exchange import acceptance, recovery_gate, venue_amend, venue_risk, venue_statement
from ...paper_exchange.portfolio_risk import Limits
from ...paper_exchange.execution import TERMINAL
from ...paper_exchange.venue_adapter import Symbol
from ...paper_exchange.venue_client import VenueError
from ...paper_exchange.venue_streams import live_status
from ...paper_exchange.venue_control import Control, Plan, VenueAudit, VenueOrder, scoped
from ..errors import APIError
from .exchange_connections import Amount, Confirm, Empty
from .exchange_security import DB, Owner, private
from .paper_exchange import _limit_orders

router = APIRouter(prefix="/exchange/venues", tags=["external accounts"], dependencies=[Depends(private)])
Name = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class AccountReview(Confirm):
    review_id: str = Field(pattern="^[a-f0-9]{64}$")


class SetRisk(AccountReview):
    action: Literal["configure", "reset"]
    limits: Limits | None = None


class ArchiveReview(Confirm):
    recovery_id: UUID
    snapshot_revision: int = Field(strict=True, ge=0, le=2**63 - 1)
    reviewed: StrictBool


class RecoveryReview(ArchiveReview, AccountReview):
    pass


class GapReview(RecoveryReview):
    request_id: UUID
    outcome: Literal["not_sent", "filled", "canceled", "rejected"]
    evidence_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,47}$", repr=False)


class Consent(AccountReview):
    confirmation: str = Field(min_length=1, max_length=40, repr=False)


class Protection(Empty):
    kind: Literal["take_profit", "stop_loss"]
    trigger: Amount


class Condition(Empty):
    kind: Literal["trigger"]
    trigger: Amount
    direction: Literal["above", "below"]


class OCO(Empty):
    kind: Literal["oco"]
    trigger: Amount
    stop_trigger: Amount
    stop_price: Amount


class Ticket(Consent):
    request_id: UUID
    symbol: Symbol
    product: Literal["spot", "swap"]
    side: Literal["BUY", "SELL"]
    quantity: Amount
    price: Amount
    position_mode: Literal["net"]
    margin_mode: Literal["cash", "cross", "isolated"]
    leverage: Amount
    reduce_only: StrictBool
    native: Annotated[Protection | Condition | OCO, Field(discriminator="kind")] | None = None


class Amend(Consent):
    request_id: UUID
    revision: int = Field(strict=True, ge=1, le=2**63 - 1)
    quantity: Amount
    price: Amount


class PlanConsent(Consent):
    source_release: UUID | None = None


class Grant(PlanConsent):
    request_id: UUID
    source_id: UUID
    budget: Amount


@contextmanager
def boundary():
    try:
        yield
    except VenueError as exc:
        codes = {"auth": 403, "permissions": 403, "restricted": 403, "configuration": 403,
                 "unavailable": 503, "disabled": 403, "not_found": 404, "invalid": 422,
                 "unconfirmed": 409, "conflict": 409, "rejected": 409, "stale": 409,
                 "busy": 409, "unsupported": 422, "limit": 409, "confirmation": 403, "risk": 409}
        code = exc.code if exc.code in codes else "unavailable"
        fields = [dict(field="risk", code=reason) for reason in control.risk_codes(exc)]
        raise APIError("venue_" + code, "Check the external account and order status", codes[code], fields) from None


async def consent(request, db, owner, name, payload):
    await access.confirm(request, owner, payload.current_password)
    a = control.target(owner.id, name)
    if isinstance(payload, AccountReview):
        if isinstance(payload, Consent) and payload.confirmation != "LIVE " + name:
            raise VenueError("confirmation")
        ctl = await db.get(Control, (a.owner, a.binding))
        if payload.review_id != control.review_id(request.app.state, a, ctl):
            raise VenueError("conflict")
    return a


def checklist(status):
    return [dict(id=k, passed=v) for k, v in status.items()]


async def account_status(db, state, a, row, shared, rehearsed):
    ctl = await db.get(Control, (a.owner, a.binding))
    recovery = await recovery_gate.status(db, a)
    armed = not recovery and control.armed(state, a, ctl)
    query = scoped(VenueOrder, a).order_by(VenueOrder.created_at.desc())
    active = list(await db.scalars(query.where(VenueOrder.status.not_in(TERMINAL))))
    recent = await db.scalars(query.where(VenueOrder.status.in_(TERMINAL)).limit(30))
    settled = not any(o.status in control.UNCERTAIN for o in active) and not (ctl and ctl.halted and active)
    stream = live_status(state, a)
    streaming = not stream or stream["phase"] == "live"
    writable = bool(a.can_write and control.operator(state) and rehearsed and control.fresh(row) and settled and streaming)
    verified = control.checked_at(state, a, ctl)
    if recovery or (a.managed and not armed and not verified):
        writable = False
    checks = dict(**shared, credentials=a.has_key_pair, limits=a.has_limits, verified_keys=verified is not None,
                  rehearsal=rehearsed, reconciliation=control.fresh(row) and streaming, orders_checked=settled)
    if recovery:
        checks["orders_checked"] = recovery["orders_verified"] and settled
        checks["reconciliation"] = recovery["funds_verified"] and streaming
        row["recovery"] = recovery
    plans = []
    grants = list(await db.scalars(scoped(Plan, a)))
    blocks = await venue_plans.last_blocks(db, a, [p.id for p in grants if p.status == "paused"])
    for p in grants:
        paused = p.status == "active" and (not armed or p.epoch != ctl.epoch)
        plans.append(dict(id=p.id, source_id=p.source_id, symbol=p.symbol, kind=p.kind, source_release=p.source_release,
                          budget=format(p.budget, "f"), used=format(p.used, "f"),
                          blocked=blocks.get(p.id) if p.status == "paused" else None,
                          status="paused" if paused else p.status))
    logs = await db.scalars(scoped(VenueAudit, a).order_by(VenueAudit.id.desc()).limit(30))
    row.update(review_id=control.review_id(state, a, ctl), stream=stream,
               checks=checklist(checks), keys_checked_at=verified,
               armed=armed, halted=bool(ctl and ctl.halted), rehearsed=rehearsed, writable=writable, plans=plans,
               orders=[o.public() for o in (*active, *recent)], audit=[dict(at=r.at, action=r.action) for r in logs])


@router.get("")
async def overview(request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    with boundary():
        configured = venue_accounts.accounts(owner.id)
        page = await venue_accounts.overview(db, owner.id, configured)
        rows = page["accounts"]
        page["detached"] = [record.public for record in await recovery_gate.detached_reviews(db, owner.id, configured)]
        shared = dict(public_quotes=state.public_quotes, operator=control.operator(state),
                      device=False, backup=False)
        evidence, now = acceptance.read(), access.now()
        matrix = acceptance.matrix(evidence, "public" if state.public_quotes else "local_synthetic", now)
        passed = {row["id"] for row in matrix["checks"] if row["status"] == "passed"}
        shared.update(device="device" in passed, backup="restore" in passed)
        proofs = {}
        for a, row in zip(configured, rows, strict=True):
            key = (a.venue, a.site)
            if key not in proofs:
                proofs[key] = await control.rehearsed(db, a)
            await account_status(db, state, a, row, shared, proofs[key])
        risk = await venue_risk.overview(db, state, owner.id, configured)
        for row in rows:
            if risk["reasons"]:
                row["writable"] = False
        checks = dict(shared)
        for key in ("credentials", "limits", "verified_keys", "rehearsal", "reconciliation", "orders_checked"):
            checks[key] = bool(rows) and all(any(c["id"] == key and c["passed"] for c in r["checks"]) for r in rows)
        return dict(**page, owner_id=owner.id, public_quotes=state.public_quotes, managed=vault_runtime.enabled(),
                    sources=await venue_plans.sources(db, owner.id) if state.public_quotes else [],
                    checks=checklist(checks), checked_at=now, acceptance=matrix, risk=risk)


@router.post("/risk", dependencies=[Depends(_limit_orders)])
async def update_risk(payload: SetRisk, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, payload.current_password)
    with boundary():
        await venue_risk.configure(db, request.app.state, owner.id, payload)
    return {"ok": True}


@router.get("/release-report")
async def release_report(request: Request, db: DB, owner: Owner) -> dict:
    """A point-in-time checklist. Do not export account IDs, balances, orders or credential fingerprints."""
    page = await overview(request, db, owner)
    proof = await control.demo_result(db, owner.id)
    return dict(
        version=acceptance.VERSION, acceptance=page["acceptance"], checked_at=page["checked_at"], public_quotes=page["public_quotes"],
        detached_pending=len(page["detached"]),
        checks=page["checks"], accounts=[
            dict(venue=row["venue"], site=row["adapter"]["site"], checks=row["checks"], keys_checked_at=row["keys_checked_at"],
                 stream=row["stream"], synced_at=row["synced_at"], armed=row["armed"], halted=row["halted"],
                 recovery_pending=bool(row.get("recovery")))
            for row in page["accounts"]
        ],
        okx_demo={k: proof[k] for k in ("site", "result", "started_at", "observed_at", "cancel_at", "finished_at", "expires_at")}
        if proof else None,
    )


@router.post("/recovery/archive", dependencies=[Depends(_limit_orders)])
async def archive_restore(payload: ArchiveReview, request: Request, db: DB, owner: Owner) -> dict:
    await access.confirm(request, owner, payload.current_password)
    with boundary():
        await recovery_gate.archive(db, owner.id, payload)
    return {"ok": True}


@router.post("/{name}/recovery/gap", dependencies=[Depends(_limit_orders)])
async def review_gap(name: Name, payload: GapReview, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        account = await consent(request, db, owner, name, payload)
        await recovery_gate.review_gap(db, account, payload)
    return {"ok": True}


@router.post("/{name}/recovery", dependencies=[Depends(_limit_orders)])
async def review_restore(name: Name, payload: RecoveryReview, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await recovery_gate.confirm(db, a, payload)
    return {"ok": True}


@router.post("/{name}/check-keys", dependencies=[Depends(_limit_orders)])
async def check_keys(name: Name, payload: AccountReview, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await control.check_keys(db, request.app.state, a, request.state.exchange_session_id)
    return {"ok": True}


@router.get("/{name}/statements")
async def statements(name: Name, db: DB, owner: Owner, day: int | None = Query(None, ge=0, le=115741),
                     offset: int = Query(0, ge=0, le=2**31 - 1), before: int | None = Query(None, ge=0, le=115741)) -> dict:
    with boundary():
        return await venue_statement.report(db, control.target(owner.id, name), day, offset, before)


@router.post("/{name}/statements/{reference}/ticket", dependencies=[Depends(_limit_orders)])
async def discrepancy(name: Name, reference: UUID, payload: Empty, db: DB, owner: Owner) -> dict:
    with boundary():
        return await venue_statement.ticket(db, control.target(owner.id, name), reference)


@router.post("/{name}/sync")
async def sync(name: Name, payload: Empty, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        access.check_order_quota(request.app.state, owner.id)
        a = control.target(owner.id, name)
        control.audit(db, a, "sync")
        await venue_accounts.sync(db, a)
    return {"ok": True}


@router.post("/{name}/arm")
async def arm(name: Name, payload: Consent, request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await control.ready(db, state, a)
        await db.commit()
        async with control.guard_identity(db, a):
            await control.verify(a, True)
        await venue_orders.relock(db, state, a, request.state.exchange_session_id)
        await control.set_control(db, state, a, True, reviewed=payload.review_id)
    return {"ok": True}


@router.post("/{name}/disarm")
async def disarm(name: Name, payload: AccountReview, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await control.disarm(db, a)
    return {"ok": True}


@router.post("/{name}/halt")
async def halt(name: Name, payload: Confirm, request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    with boundary():
        await access.confirm(request, owner, payload.current_password, emergency=True)
        a = control.target(owner.id, name)
        await control.set_control(db, state, a, False)
        if await venue_orders.drain(db, state, a, request.state.exchange_session_id):
            raise VenueError("unconfirmed")
    return {"ok": True}


@router.post("/{name}/orders", dependencies=[Depends(_limit_orders)])
async def place(name: Name, payload: Ticket, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        fields = payload.model_dump(exclude={"confirmation", "review_id", "request_id", "current_password"},
                                    exclude_none=True)
        await venue_orders.submit(db, request.app.state, a, payload.request_id, fields,
                                  session_id=request.state.exchange_session_id)
    return {"ok": True}


@router.post("/{name}/orders/{rid}/amend", dependencies=[Depends(_limit_orders)])
async def amend(name: Name, rid: UUID, payload: Amend, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await venue_amend.submit(db, request.app.state, a, rid, payload.request_id, payload.revision,
                                 dict(quantity=payload.quantity, price=payload.price), request.state.exchange_session_id)
    return {"ok": True}


@router.post("/{name}/orders/{rid}/refresh", dependencies=[Depends(_limit_orders)])
async def refresh(name: Name, rid: UUID, payload: Empty, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        await venue_orders.manage(db, request.app.state, control.target(owner.id, name), rid,
                                  session_id=request.state.exchange_session_id)
    return {"ok": True}


@router.post("/{name}/orders/{rid}/cancel")
async def cancel(name: Name, rid: UUID, payload: Confirm, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await venue_orders.manage(db, request.app.state, a, rid, cancel=True, session_id=request.state.exchange_session_id)
    return {"ok": True}


@router.post("/{name}/plans")
async def authorize(name: Name, payload: Grant, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await venue_plans.authorize(db, request.app.state, a, payload.request_id, payload.source_id,
                                    Decimal(payload.budget), source_release=payload.source_release)
    return {"ok": True}


@router.post("/{name}/plans/{pid}/resume")
async def resume(name: Name, pid: UUID, payload: PlanConsent, request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await venue_plans.change(db, request.app.state, a, pid, "resume", request.state.exchange_session_id,
                                 source_release=payload.source_release)
    return {"ok": True}


@router.post("/{name}/plans/{pid}/{action}")
async def stop_plan(name: Name, pid: UUID, action: Literal["pause", "exit"], payload: Confirm,
                    request: Request, db: DB, owner: Owner) -> dict:
    with boundary():
        a = await consent(request, db, owner, name, payload)
        await venue_plans.change(db, request.app.state, a, pid, action, request.state.exchange_session_id)
    return {"ok": True}
