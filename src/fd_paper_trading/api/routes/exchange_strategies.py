"""Authenticated paper template runs and opt-in public trading signals."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from ...paper_exchange import access, copy_attribution, fill_channels, rankings, strategies, strategy_versions as versions
from ...paper_exchange.leaders import STEP
from ...paper_exchange.service import Exchange
from ...paper_exchange.workshop import Workshop
from .exchange_security import Owner, private
from .paper_exchange import Command, Quoted, _Amount, _Symbol, _exchange, _limit_orders

router = APIRouter(prefix="/exchange", tags=["local template strategies"], dependencies=[Depends(private)])
Venue = Annotated[Exchange, Depends(_exchange)]
_Finite = Annotated[float, Field(strict=True, allow_inf_nan=False)]
_Writes = [Depends(_limit_orders)]


class Strategy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: _Symbol
    template: str = Field(min_length=1, max_length=32)
    params: dict[str, StrictInt | _Finite] = Field(min_length=1, max_length=5)
    budget: _Amount


_Series = Annotated[list[StrictInt | _Finite], Field(min_length=1, max_length=strategies.SCAN_LIMIT)]


class Scan(Strategy):
    grid: dict[str, _Series] = Field(min_length=1, max_length=4)


class Funding(Quoted):
    budget: _Amount
    stop_pct: _Amount | None = None
    take_pct: _Amount | None = None
    mirror: StrictBool = False


class Start(Strategy, Funding):
    pass


class Subscribe(Funding):
    fixed: _Amount


class ShareChannel(Command):
    owner: UUID
    symbol: _Symbol
    product: Literal["spot", "futures"]
    consent: StrictBool


class FollowChannel(Quoted):
    budget: _Amount
    fixed: _Amount
    stop_pct: _Amount
    slippage_pct: _Amount
    leverage: StrictInt = Field(ge=1, le=5)


class Publish(Command):
    alias: str = Field(pattern=r"^[a-zA-Z0-9_]{3,20}$")
    share_performance: StrictBool = False


class SelectedPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    release: UUID
    last_bar: StrictInt = Field(ge=0)


class PortfolioControl(Command):
    operation: Literal["pause", "resume"]
    expected_sequence: StrictInt = Field(ge=1)
    plans: list[SelectedPlan] = Field(min_length=1, max_length=strategies.MAX_FUNDED_PLANS)


@router.post("/strategies/portfolio", dependencies=_Writes)
async def portfolio_control(payload: PortfolioControl, owner: Owner, exchange: Venue) -> dict:
    fields = payload.model_dump(mode="json", exclude={"request_id"})
    return await exchange.execute(payload.request_id, {"action": "strategy_portfolio", **fields})


@router.get("/strategies")
async def templates(exchange: Venue) -> dict:
    return strategies.catalog()


async def _workshop(request: Request, exchange: Venue) -> Workshop:
    # Authentication already captured the owner. Return the read connection
    # to the pool before fetching the snapshot and running CPU-bound replays.
    await exchange.session.rollback()
    return request.app.state.exchange_workshop


Lab = Annotated[Workshop, Depends(_workshop)]


@router.post("/strategies/backtest")
async def backtest(payload: Strategy, exchange: Venue, workshop: Lab) -> dict:
    now = exchange.clock()
    return await workshop.preview(exchange.user_id, exchange.tape, payload.model_dump(), now - now % STEP)


@router.post("/strategies/scan")
async def scan(payload: Scan, exchange: Venue, workshop: Lab) -> dict:
    now = exchange.clock()
    return await workshop.run(exchange.user_id, exchange.tape, payload.model_dump(), now - now % STEP)


@router.post("/strategies", dependencies=_Writes)
async def start(payload: Start, exchange: Venue) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {"action": "strategy_start", **fields})


@router.post("/strategies/{plan_id}/publish", dependencies=_Writes)
async def publish(plan_id: UUID, payload: Publish, owner: Owner, exchange: Venue) -> dict:
    # Owner checks the interactive session and locks before the wallet, in the
    # same order as an operator disabling this account and removing its listings.
    return await exchange.execute(payload.request_id, {
        "action": "copy_control", "operation": "publish", "id": str(plan_id), "alias": payload.alias,
        **({"share_performance": True} if payload.share_performance else {}),
    })


@router.post("/strategies/{plan_id}/unpublish", dependencies=_Writes)
async def unpublish(plan_id: UUID, payload: Command, owner: Owner, exchange: Venue) -> dict:
    return await exchange.execute(payload.request_id, {
        "action": "copy_control", "operation": "unpublish", "id": str(plan_id),
    })


class Reviewed(Command):
    review_id: str = Field(pattern="^[a-f0-9]{64}$")


class Candidate(Reviewed):
    template: str = Field(min_length=1, max_length=32)
    params: dict[str, StrictInt | _Finite] = Field(min_length=1, max_length=5)


class Shadow(Reviewed):
    version: StrictInt = Field(ge=1, le=versions.MAX_VERSIONS)
    operation: Literal["shadow", "stop"]


class Switch(Reviewed):
    version: StrictInt = Field(ge=1, le=versions.MAX_VERSIONS)
    operation: Literal["promote", "rollback"]
    current_password: str = Field(min_length=1, max_length=128, repr=False)


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    release: UUID
    bar_end: StrictInt = Field(ge=0, le=9999999999)


@router.get("/strategies/archive")
async def archived_strategies(owner: Owner, exchange: Venue, before: UUID | None = None) -> dict:
    return await versions.archive(exchange, before)


@router.get("/strategies/{plan_id}/performance")
async def performance(request: Request, plan_id: UUID, owner: Owner, exchange: Venue,
                      before: int | None = Query(None, ge=1, le=2**63 - 1),
                      as_of: int | None = Query(None, ge=0, le=2**63 - 1)) -> dict:
    # A single page aggregates the full release history at a fixed watermark.
    with request.app.state.workspace_limits.compute.claim(owner.id):
        return await versions.performance(exchange, plan_id, before, as_of)


@router.get("/strategies/{plan_id}/versions")
async def version_history(plan_id: UUID, owner: Owner, exchange: Venue,
                          before: int | None = Query(None, ge=1, le=9999999999)) -> dict:
    return await versions.history(exchange, plan_id, before)


@router.post("/strategies/{plan_id}/versions", dependencies=_Writes)
async def save_version(plan_id: UUID, payload: Candidate, owner: Owner, exchange: Venue) -> dict:
    return await versions.change(exchange, plan_id, "save", payload)


@router.post("/strategies/{plan_id}/shadow", dependencies=_Writes)
async def shadow(plan_id: UUID, payload: Shadow, owner: Owner, exchange: Venue) -> dict:
    return await versions.change(exchange, plan_id, payload.operation, payload)


@router.post("/strategies/{plan_id}/release", dependencies=_Writes)
async def switch(plan_id: UUID, payload: Switch, request: Request, owner: Owner, exchange: Venue) -> dict:
    await access.confirm(request, owner, payload.current_password)
    return await versions.change(exchange, plan_id, payload.operation, payload)


@router.post("/strategies/{plan_id}/replay")
async def replay(plan_id: UUID, payload: Sample, request: Request, owner: Owner, exchange: Venue) -> dict:
    return await versions.replay(exchange, plan_id, payload.release, payload.bar_end,
                                 request.app.state.exchange_workshop)


@router.get("/traders")
async def traders(exchange: Venue, days: Literal["7", "30", "90"] | None = None) -> dict:
    return await strategies.traders(exchange.session, exchange.user_id, exchange.clock(), int(days) if days else None)


@router.get("/traders/{publication_id}/evidence")
async def evidence(request: Request, publication_id: UUID, owner: Owner, exchange: Venue,
                   days: Literal["7", "30", "90"] = "30") -> dict:
    with request.app.state.workspace_limits.compute.claim(owner.id):
        return await rankings.evidence(exchange.session, owner.id, publication_id.hex, exchange.clock(), int(days))


@router.get("/fill-channels")
async def channels(owner: Owner, exchange: Venue, symbol: _Symbol | None = None,
                   before_at: int | None = Query(None, ge=0, le=2**53 - 1), before_id: UUID | None = None):
    before = (before_at, before_id.hex) if before_at is not None and before_id else None
    return await fill_channels.listing(exchange.session, owner.id, before, symbol)


@router.post("/fill-channels", dependencies=_Writes)
async def share_channel(payload: ShareChannel, owner: Owner, exchange: Venue):
    if not payload.consent or payload.owner != owner.id:
        from ...errors import APIError

        raise APIError("forbidden", "Confirm sharing from your current account", 403)
    return await fill_channels.share(exchange, payload.request_id, payload.product, payload.symbol)


@router.get("/fill-channels/{channel_id}")
async def channel_signals(channel_id: UUID, owner: Owner, exchange: Venue):
    return await fill_channels.recent(exchange.session, owner.id, channel_id.hex)


@router.delete("/fill-channels/{channel_id}", dependencies=_Writes)
async def end_channel(channel_id: UUID, owner: Owner, exchange: Venue):
    await fill_channels.revoke(exchange.session, owner.id, channel_id.hex)
    await exchange.session.commit()
    return {"active": False}


@router.post("/fill-channels/{channel_id}/copy", dependencies=_Writes)
async def follow_channel(channel_id: UUID, payload: FollowChannel, owner: Owner, exchange: Venue):
    fields = payload.model_dump(exclude={"request_id"})
    return await exchange.execute(payload.request_id, {
        "action": "fill_copy", "id": channel_id.hex, "mirror": False, **fields,
    })


@router.get("/copies/archive")
async def archived_copies(owner: Owner, exchange: Venue, before: UUID | None = None) -> dict:
    return await copy_attribution.archive(exchange.session, owner.id, before)


@router.get("/copies/{plan_id}/attribution")
async def attribution(request: Request, plan_id: UUID, owner: Owner, exchange: Venue,
                      before: int | None = Query(None, ge=1, le=2**63 - 1),
                      as_of: int | None = Query(None, ge=0, le=2**63 - 1)) -> dict:
    with request.app.state.workspace_limits.compute.claim(owner.id):
        return await copy_attribution.attribution(exchange.session, owner.id, plan_id, before, as_of)


@router.post("/traders/{publication_id}/copy", dependencies=_Writes)
async def follow(publication_id: UUID, payload: Subscribe, exchange: Venue) -> dict:
    fields = payload.model_dump(exclude={"request_id"}, exclude_none=True)
    return await exchange.execute(payload.request_id, {
        "action": "trader_copy", "id": publication_id.hex, **fields,
    })
