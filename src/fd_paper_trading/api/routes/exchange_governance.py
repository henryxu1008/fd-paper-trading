"""Scoped administration of the local practice venue."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import Field, StrictBool, StringConstraints

from ...errors import APIError
from ...paper_exchange import access, governance, operations, permissions
from ...persistence.models import User
from .exchange_security import DB, Owner
from .exchange_workspace import export_slot
from .paper_exchange import Command

router = APIRouter()


def allow(permission):
    async def principal(db: DB, user: Owner):
        return await permissions.require(db, user, permission)

    return Depends(principal)


Manager = Annotated[User, allow("roles")]
Operator = Annotated[User, allow("operations")]
Analyst = Annotated[User, allow("analytics")]
Exporter = Annotated[User, allow("analytics_export")]
Revision = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
Days = Literal["7", "30", "90"]


class Approval(Command):
    password: str = Field(min_length=1, max_length=128, repr=False)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200, pattern=r"^[^\x00]*$")]


class RoleChange(Approval):
    role: permissions.Role
    previous_role: permissions.Role


class Switches(Approval):
    enrollment_open: StrictBool
    claims_open: StrictBool
    revision: Revision


class Content(Approval):
    kind: Literal["announcement", "activity"]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]*$")]
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000, pattern=r"^[^\x00]*$")]
    start: int = Field(strict=True, ge=0, le=4_102_444_800)
    end: int = Field(strict=True, ge=0, le=4_102_444_800)
    published: StrictBool


class Update(Content):
    revision: Revision


@router.post("/users/{user_id}/role")
async def assign(user_id: UUID, data: RoleChange, request: Request, db: DB, actor: Manager) -> dict:
    await access.confirm(request, actor, data.password)
    return await governance.change(db, actor, data, "set_role", user_id)


@router.post("/settings")
async def settings(data: Switches, request: Request, db: DB, actor: Operator) -> dict:
    await access.confirm(request, actor, data.password)
    return await governance.change(db, actor, data, "settings")


@router.get("/content")
async def listing(request: Request, db: DB, actor: Operator,
                  before: int | None = Query(None, ge=1, le=2**63 - 1)) -> dict:
    return await governance.listing(db, actor.id, request.app.state.exchange_clock(), before=before)


@router.post("/content")
async def create(data: Content, request: Request, db: DB, actor: Operator) -> dict:
    await access.confirm(request, actor, data.password)
    return await governance.change(db, actor, data, data.kind)


@router.post("/content/{content_id}")
async def edit(content_id: Annotated[int, Path(ge=1, le=2**63 - 1)], data: Update, request: Request,
               db: DB, actor: Operator) -> dict:
    await access.confirm(request, actor, data.password)
    return await governance.change(db, actor, data, data.kind, content_id)


@router.get("/analytics")
async def report(request: Request, db: DB, actor: Analyst, days: Days = "30") -> dict:
    with request.app.state.workspace_limits.compute.claim(actor.id):
        return await operations.analytics(db, request.app.state.exchange_clock(), int(days))


@router.get("/analytics.csv", dependencies=[Depends(export_slot)])
async def export(request: Request, db: DB, actor: Exporter, days: Days = "30",
                 as_of: int | None = Query(None, ge=0, le=4_102_444_800),
                 snapshot: str | None = Query(None, pattern="^[a-f0-9]{64}$")) -> Response:
    now = request.app.state.exchange_clock()
    if (as_of is None) != (snapshot is None):
        raise APIError("incomplete_snapshot", "Provide both the report cutoff and its snapshot", 422)
    if as_of is not None and as_of > now:
        raise APIError("report_changed", "The report cutoff is in the future. Refresh before export", 409)
    with request.app.state.workspace_limits.compute.claim(actor.id):
        report = await operations.analytics(db, now if as_of is None else as_of, int(days))
        if snapshot is not None and snapshot != report["snapshot"]:
            raise APIError("report_changed", "The underlying records changed. Refresh before export", 409)
        body = operations.analytics_csv(report)
    await operations.record_export(db, actor, "analytics_export", f"analytics/{days}d",
                                   {"start": report["start"], "end": report["as_of"], "snapshot": report["snapshot"]})
    return Response(body, media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="fd-paper-analytics.csv"', "Cache-Control": "no-store",
    })
