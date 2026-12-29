"""Opt-in discussions and moderation for the authenticated local venue."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field, StrictBool

from ...paper_exchange import access, social, social_moderation
from ..errors import APIError
from .exchange_admin import Moderator
from .exchange_security import DB, Owner, Principal, private
from .exchange_strategies import Venue
from .paper_exchange import Command

router = APIRouter(prefix="/exchange/social", tags=["local community"], dependencies=[Depends(private)])
Identifier = Annotated[int, Path(gt=0, le=2**63 - 1)]
Before = Annotated[int | None, Query(gt=0, le=2**63 - 1)]
Days = Literal["7", "30", "90"]
Handle = Annotated[str, Field(pattern=r"^Paper-[A-F0-9]{12}$")]


def _limit(request: Request, user: Principal):
    if not request.app.state.social_limiter.allow(user.id):
        raise APIError("rate_limited", "Too many community requests", 429)


_writes = [Depends(_limit)]


class Post(Command):
    text: str = Field(min_length=1, max_length=500)
    consent: StrictBool = False
    publication_id: str | None = Field(None, pattern="^[0-9a-f]{32}$")


class Comment(Command):
    text: str = Field(min_length=1, max_length=280)
    consent: StrictBool = False


class Save(Command):
    saved: StrictBool


class Flag(Command):
    reason: str = Field(min_length=3, max_length=200)


class Decision(Flag):
    password: str = Field(min_length=1, max_length=128, repr=False)


class Resolve(Decision):
    action: Literal["hide", "dismiss"]
    policy: Literal["spam", "abuse", "misleading", "other"] | None = None


class Review(Decision):
    action: Literal["restore", "uphold"]


@router.get("/posts")
async def feed(
    exchange: Venue, view: Literal["all", "mine", "saved"] = "all", author: Handle | None = None,
    before: Before = None, days: Days = "30",
) -> dict:
    return await social.feed(exchange, view, author, before, int(days))


@router.get("/profile/{author}")
async def profile(exchange: Venue, author: Handle, days: Days = "30") -> dict:
    return await social.profile(exchange, author, int(days))


@router.get("/posts/{post_id}/comments")
async def comments(exchange: Venue, post_id: Identifier, before: Before = None) -> dict:
    return await social.comments(exchange, post_id, before)


@router.get("/reports")
async def reports(db: DB, admin: Moderator, view: Literal["open", "closed"] = "open", before: Before = None) -> dict:
    return await social_moderation.reports(db, admin, view, before)


@router.get("/my-reports")
async def my_reports(db: DB, owner: Owner, before: Before = None) -> dict:
    return await social_moderation.my_reports(db, owner.id, before)


@router.get("/cases")
async def cases(db: DB, owner: Owner, before: Before = None) -> dict:
    return await social_moderation.cases(db, owner, before)


@router.get("/appeals")
async def appeals(db: DB, admin: Moderator, view: Literal["open", "closed"] = "open", before: Before = None) -> dict:
    return await social_moderation.cases(db, admin, before, review_view=view)


async def _write(db, actor, data: Command, operation, target=None):
    fields = data.model_dump(exclude={"password", "request_id"}, exclude_none=True)
    return await social.execute(db, actor, data.request_id, operation, target, fields)


@router.post("/posts", dependencies=_writes)
async def post(data: Post, db: DB, owner: Owner) -> dict:
    return await _write(db, owner, data, "post")


@router.post("/posts/{post_id}/comments", dependencies=_writes)
async def comment(post_id: Identifier, data: Comment, db: DB, owner: Owner) -> dict:
    return await _write(db, owner, data, "comment", post_id)


@router.post("/posts/{post_id}/save", dependencies=_writes)
async def save(post_id: Identifier, data: Save, db: DB, owner: Owner) -> dict:
    return await _write(db, owner, data, "save", post_id)


@router.post("/items/{item_id}/withdraw", dependencies=_writes)
async def withdraw(item_id: Identifier, data: Command, db: DB, owner: Owner) -> dict:
    return await _write(db, owner, data, "withdraw", item_id)


@router.post("/items/{item_id}/report", dependencies=_writes)
async def report(item_id: Identifier, data: Flag, db: DB, owner: Owner) -> dict:
    return await _write(db, owner, data, "report", item_id)


@router.post("/reports/{report_id}/resolve", dependencies=_writes)
async def resolve(report_id: Identifier, data: Resolve, db: DB, admin: Moderator, request: Request) -> dict:
    await access.confirm(request, admin, data.password)
    return await _write(db, admin, data, "resolve", report_id)


@router.post("/cases/{case_id}/appeal", dependencies=_writes)
async def appeal(case_id: Identifier, data: Flag, db: DB, owner: Owner) -> dict:
    return await _write(db, owner, data, "appeal", case_id)


@router.post("/appeals/{case_id}/resolve", dependencies=_writes)
async def review(case_id: Identifier, data: Review, db: DB, admin: Moderator, request: Request) -> dict:
    await access.confirm(request, admin, data.password)
    return await _write(db, admin, data, "review", case_id)
