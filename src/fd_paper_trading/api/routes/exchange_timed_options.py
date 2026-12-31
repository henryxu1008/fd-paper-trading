"""Read trial contract terms and edit them as a full administrator."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from ...paper_exchange import access, timed_options
from ..errors import APIError
from .exchange_security import DB, private
from .exchange_trial import Administrator

router = APIRouter(tags=["Trial timed options"], dependencies=[Depends(private)])
PUBLIC = "/exchange/options/terms"
ADMIN = "/exchange/admin/options/terms"


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictInt = Field(ge=0, lt=2**53 - 1)
    rates: dict[str, Annotated[StrictInt, Field(ge=1, le=timed_options.MAX_RETURN_BPS)] | None]

    @field_validator("rates")
    @classmethod
    def known_expiries(cls, rates):
        if rates.keys() != {str(seconds) for seconds in timed_options.DURATIONS}:
            raise ValueError("Submit all five supported durations")
        return rates


def require_trial(request: Request) -> None:
    if getattr(request.app.state, "trial", None) is None:
        raise APIError("not_found", "Timed contracts are only available in the isolated trial", 404)


@router.get(PUBLIC)
async def read_terms(db: DB, request: Request) -> dict:
    require_trial(request)
    return await timed_options.read(db)


@router.put(ADMIN)
async def edit_terms(data: Terms, db: DB, admin: Administrator, request: Request) -> dict:
    require_trial(request)
    access.limit(request, admin.id)
    return await timed_options.update(db, admin, data.revision, data.rates)
