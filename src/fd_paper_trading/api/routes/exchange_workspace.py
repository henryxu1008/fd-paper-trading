"""Personal resource usage. The authenticated principal is the only owner selector."""
from uuid import uuid5

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from ...paper_exchange.models import CopyPlan, VenueConfig
from ...paper_exchange.strategies import MAX_FUNDED_PLANS
from ..errors import APIError
from .exchange_security import DB, Owner, Principal, private

router = APIRouter(prefix="/exchange", tags=["local workspace"], dependencies=[Depends(private)])


async def export_slot(request: Request, user: Principal):
    # Request-scoped dependencies run through the final streaming response
    # chunk and are unwound on disconnect, errors and cancellation.
    limits = request.app.state.workspace_limits
    with limits.exports.claim(user.id):
        if not limits.export_rate.allow(user.id):
            raise APIError("rate_limited", "Too many export requests", 429)
        yield


@router.get("/workspace")
async def workspace(request: Request, db: DB, owner: Owner) -> dict:
    state = request.app.state
    deployment = await db.scalar(select(VenueConfig.workspace_id).where(VenueConfig.id == 1))
    # Template, trader and bot plans share the existing funded-plan cap.
    # Demo leaders have no spec (SQL NULL or a JSON null on legacy stores).
    plans = await db.scalar(select(func.count()).select_from(CopyPlan).where(
        CopyPlan.user_id == owner.id, CopyPlan.status != "STOPPED", func.jsonb_typeof(CopyPlan.spec) == "object",
    ))
    return {
        "plans": {"used": plans, "limit": MAX_FUNDED_PLANS},
        "id": uuid5(deployment, str(owner.id)),
        "owner_id": owner.id,
        "source": state.exchange_tape.name,
        "resources": state.workspace_limits.usage(owner.id),
        "orders": {"per_second": state.exchange_limiter.rate, "burst": state.exchange_limiter.burst},
    }
