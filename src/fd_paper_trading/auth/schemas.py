"""Pydantic request/response schemas for authentication."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

# Lightweight email pattern (avoids an extra `email-validator` dependency).
_EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class UserRegister(BaseModel):
    email: str = Field(pattern=_EMAIL_PATTERN, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    trial_code: str | None = Field(default=None, max_length=128, repr=False)
    referral_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{12}$")


class UserLogin(BaseModel):
    email: str = Field(pattern=_EMAIL_PATTERN, max_length=320)
    password: str
    factor: str | None = Field(default=None, max_length=64, repr=False)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: uuid.UUID


class ApiTokenCreate(BaseModel):
    name: str = Field(default="default", min_length=1, max_length=120)
    current_password: str | None = Field(default=None, max_length=128, repr=False)


class ApiTokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    # Only populated on creation; never returned by list endpoints.
    token: str | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    is_admin: bool = False
    created_at: datetime
