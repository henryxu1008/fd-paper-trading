"""Local simulated BTC/USDT and read-only XAU/USD catalogue."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.dependencies import get_current_user, get_session
from ...paper_markets.service import MarketAuthority, market_for_account
from ...persistence.models import User

router = APIRouter(prefix="/accounts/{account_id}/paper-markets", tags=["local paper markets"])


async def _market(
    account_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> MarketAuthority:
    return await market_for_account(session, user.id, account_id)


@router.get("")
async def catalogue(request: Request, source: MarketAuthority = Depends(_market)) -> dict:
    return {"items": await source.catalogue(request.app.state.paper_market_clock())}


@router.get("/{symbol}/bars")
async def bars(
    symbol: Literal["BTC-USDT", "XAU-USD"],
    request: Request,
    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1m",
    limit: Annotated[int, Query(ge=1, le=200)] = 120,
    source: MarketAuthority = Depends(_market),
) -> dict:
    return {
        "symbol": symbol, "timeframe": timeframe, "source": "local_synthetic",
        "bars": await source.bars(symbol, timeframe, limit, request.app.state.paper_market_clock()),
    }
