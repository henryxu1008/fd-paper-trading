"""Manual identity review for interactive sessions and full administrators."""

from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ...paper_exchange import access, identity_materials, identity_review
from ..errors import APIError
from .exchange_governance import Revision
from .exchange_security import DB, Owner, private
from .exchange_trial import Administrator
from .paper_exchange import Command

router = APIRouter(tags=["identity review"], dependencies=[Depends(private)])
CUSTOMER = "/exchange/identity-review"
ADMIN = "/exchange/admin/identity-reviews"


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(strict=True, ge=0, le=2**63 - 1)
    cpf: str | None = Field(default=None, min_length=11, max_length=14, repr=False)
    front: str = Field(max_length=identity_materials.PHOTO_CHARS, repr=False)
    back: str | None = Field(default=None, max_length=identity_materials.PHOTO_CHARS, repr=False)
    legal_name: str | None = Field(default=None, min_length=1, max_length=120, repr=False)
    document_type: Literal["identity_card", "passport", "driver_license"] | None = None
    document_number: str | None = Field(default=None, min_length=1, max_length=40, repr=False)
    selfie: str | None = Field(default=None, max_length=identity_materials.PHOTO_CHARS, repr=False)

    @model_validator(mode="after")
    def check_document(self) -> Self:
        fields = (self.legal_name, self.document_type, self.document_number)
        if all(value is None for value in fields) and self.selfie is None:
            if self.cpf is not None:
                return self  # Accept submissions from clients that predate document details.
        if not all(value and value == value.strip() and value.isprintable() for value in fields):
            raise ValueError("Complete the document details")
        if self.document_type != "passport" and not self.back:
            raise ValueError("Upload the back of the document")
        if self.document_type == "passport" and self.back is not None:
            raise ValueError("Submit only the passport photo page")
        return self


class Review(Command):
    revision: Revision
    decision: identity_review.Decision
    reason: identity_review.Reason


def upload_key(request: Request) -> str | None:
    state = request.app.state
    key = state.exchange_identity_key
    return key if getattr(state, "trial", None) and key != state.exchange_factor_key else None


def require_key(request: Request) -> str:
    key = upload_key(request)
    if not key:
        raise APIError("identity_intake_unavailable", "Identity document intake is unavailable", 503)
    return key


async def read_upload(request: Request) -> Submission:
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise APIError("invalid_identity_upload", "Send a valid identity submission", 415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > identity_materials.BODY_BYTES:
            raise APIError("invalid_identity_photo", "The upload exceeds the allowed size", 413)
        body.extend(chunk)
    try:
        return Submission.model_validate_json(body)
    except ValidationError:
        raise APIError("invalid_identity_upload", "Check the identity submission", 422) from None


@router.get(CUSTOMER)
async def status(db: DB, user: Owner, request: Request) -> dict:
    return {**await identity_review.read(db, user.id), "intake_available": bool(upload_key(request))}


@router.post(CUSTOMER)
async def submit(db: DB, user: Owner, request: Request) -> dict:
    access.limit(request, user.id)
    key = require_key(request)
    data = await read_upload(request)
    sealed = identity_materials.seal(
        key, user.id, data.cpf, data.front, data.back, legal_name=data.legal_name,
        document_type=data.document_type, document_number=data.document_number, selfie=data.selfie,
    )
    return {**await identity_review.submit(db, user, data.revision, sealed), "intake_available": True}


@router.get(ADMIN)
async def requests(db: DB, admin: Administrator, status: identity_review.Status | None = None,
                   offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
                   q: Annotated[str, Query(max_length=320)] = "") -> dict:
    return await identity_review.queue(db, status, offset, q.strip())


@router.get(ADMIN + "/{user_id}/materials")
async def materials(user_id: UUID, revision: Annotated[int, Query(ge=1, le=2**63 - 1)],
                    db: DB, admin: Administrator, request: Request) -> dict:
    access.limit(request, admin.id)
    return await identity_review.open_materials(db, admin, user_id, revision, require_key(request))


@router.post(ADMIN + "/{user_id}")
async def decide(user_id: UUID, data: Review, db: DB, admin: Administrator, request: Request) -> dict:
    access.limit(request, admin.id)
    return await identity_review.decide(db, admin, user_id, decision=data.decision, reason=data.reason,
                                        revision=data.revision, request_id=data.request_id)
