"""Interactive-session-only journal. Private search text belongs in request bodies."""

import unicodedata
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...paper_exchange import journal
from ...paper_exchange.service import Exchange, resolve_pair
from .exchange_review import _download
from .exchange_security import private, session_owner
from .exchange_workspace import export_slot
from .paper_exchange import _Symbol, _exchange

router = APIRouter(prefix="/exchange/journal", tags=["practice journal"],
                   dependencies=[Depends(private), Depends(session_owner)])
Venue = Annotated[Exchange, Depends(_exchange)]
OrderId = Annotated[str, Path(min_length=1, max_length=36)]
Emotion = Literal["calm", "confident", "anxious", "impulsive", "frustrated"]


def _tag(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    if not 1 <= len(normalized) <= 20 or any(
        c in ",、" or unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in normalized
    ):
        raise ValueError("Use 1 to 20 characters without commas or control characters")
    return normalized


class JournalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: UUID | None
    notes: str = Field(min_length=1, max_length=2000)
    rating: int = Field(strict=True, ge=1, le=5)
    tags: list[str] = Field(max_length=5)
    emotion: Emotion

    @field_validator("notes")
    @classmethod
    def check_notes(cls, value):
        if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\r\t" for c in value):
            raise ValueError("Use plain text")
        return value

    @field_validator("tags")
    @classmethod
    def check_tags(cls, values):
        tags = [_tag(v) for v in values]
        if len(tags) != len(set(tags)):
            raise ValueError("Remove duplicate tags")
        return tags


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    symbol: _Symbol | None = None
    product: Literal["spot", "futures", "options"] | None = None
    emotion: Emotion | None = None
    tag: str | None = None
    q: str | None = Field(None, max_length=80)
    before: int | None = Field(None, strict=True, gt=0, le=2**63 - 1)

    @field_validator("symbol")
    @classmethod
    def check_symbol(cls, value):
        if value:
            resolve_pair(value)
        return value

    @field_validator("q")
    @classmethod
    def check_keyword(cls, value):
        if value and "\0" in value:
            raise ValueError("Use plain text")
        return value

    @field_validator("tag")
    @classmethod
    def check_tag(cls, value):
        return _tag(value) if value is not None else None


@router.post("/search")
async def search(filters: Filters, exchange: Venue) -> dict:
    return await journal.search(exchange, filters)


@router.post("/export", dependencies=[Depends(export_slot)])
async def download(filters: Filters, exchange: Venue) -> Response:
    return Response(await journal.export_csv(exchange, filters), media_type="text/csv", headers=_download("journal"))


@router.get("/{order_id}")
async def entry(order_id: OrderId, exchange: Venue) -> dict:
    return await journal.read(exchange, order_id)


@router.put("/{order_id}")
async def save(order_id: OrderId, data: JournalInput, exchange: Venue) -> dict:
    return await journal.change(exchange, order_id, data.version, data)


@router.delete("/{order_id}", status_code=204)
async def delete(order_id: OrderId, version: UUID, exchange: Venue) -> None:
    await journal.change(exchange, order_id, version)
