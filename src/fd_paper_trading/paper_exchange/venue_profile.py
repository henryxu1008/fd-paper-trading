"""Non-secret account policy shared by environment and system-vault bindings."""
import re
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_serializer, field_validator, model_validator

from .venue_adapter import Adapter, DEFAULT_SPOT, MAX_SPOT, Site, Symbol, Venue

Uid = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,63}$")]
Credentials = tuple[str, str, str]


def credentials(venue: str, values) -> Credentials | None:
    count = 3 if venue == "okx" else 2
    if (not isinstance(values, (tuple, list)) or len(values) != count
            or not all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,512}", s) for s in values)):
        return None
    return values[0], values[1], values[2] if count == 3 else ""


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    owner: UUID
    venue: Venue
    site: Site = Site.GLOBAL
    spot_symbols: tuple[Symbol, ...] = Field(default=DEFAULT_SPOT, min_length=1, max_length=MAX_SPOT)
    private_stream: StrictBool = False
    max_order: Decimal = Decimal(0)
    max_daily: Decimal = Decimal(0)
    max_leverage: StrictInt = Field(default=1, ge=1, le=125)
    allow_swap: StrictBool = False
    allow_auto: StrictBool = False

    @field_validator("max_order", "max_daily", mode="before")
    @classmethod
    def _limit(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?", value):
            raise ValueError("Invalid limit")
        return Decimal(value)

    @field_serializer("max_order", "max_daily")
    def _decimal(self, value):
        return format(value, "f")

    @model_validator(mode="after")
    def _policy(self):
        if not self.adapter.swaps and self.allow_swap:
            raise ValueError("Swaps unavailable for this account")
        if self.max_order > self.max_daily:
            raise ValueError("Order limit exceeds daily limit")
        return self

    @property
    def adapter(self):
        return Adapter(self.venue, self.site, False, self.spot_symbols)


def unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Duplicate configuration field")
    return row
