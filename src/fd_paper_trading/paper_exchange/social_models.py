"""Community consent, private bookmarks and moderation records for one local venue."""

import secrets
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..persistence.base import ExchangeBase
from ..persistence.models import User


class Profile(ExchangeBase):
    # Independent of public strategy aliases, invitation codes and contest nicknames.
    __tablename__ = "exchange_social_profiles"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    alias: Mapped[str] = mapped_column(String(18), unique=True, default=lambda: "Paper-" + secrets.token_hex(6).upper())


class Item(ExchangeBase):
    """One namespace for posts and one-level comments. Retain evidence for moderation."""

    __tablename__ = "exchange_social_items"
    __table_args__ = (
        CheckConstraint("post_id IS NULL OR publication_id IS NULL"),
        CheckConstraint("char_length(text) BETWEEN 1 AND CASE WHEN post_id IS NULL THEN 500 ELSE 280 END"),
        Index("ix_exchange_social_threads", "post_id", "id"),
        Index("ix_exchange_social_authors", "user_id", "post_id", "id"),
        Index("ix_exchange_social_listings", "publication_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(Profile.user_id))
    post_id: Mapped[int | None] = mapped_column(ForeignKey("exchange_social_items.id"))
    # An opt-in id is permanently retired on unpublish. Never null it on
    # deletion: that would turn a withdrawn share into an ordinary text post.
    publication_id: Mapped[str | None] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[int] = mapped_column(BigInteger)
    withdrawn: Mapped[bool] = mapped_column(default=False)
    hidden: Mapped[bool] = mapped_column(default=False)


class Bookmark(ExchangeBase):
    __tablename__ = "exchange_social_saves"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey(Item.id), primary_key=True)


class Report(ExchangeBase):
    __tablename__ = "exchange_social_reports"
    __table_args__ = (
        UniqueConstraint("user_id", "item_id"),
        CheckConstraint("status IN ('open','dismissed','hidden')"),
        Index("ix_exchange_social_queue", "status", "id"),
        Index("ix_exchange_social_targets", "item_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey(Item.id))
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    reason: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12), default="open")
    decision: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[int | None] = mapped_column(BigInteger)


class Receipt(ExchangeBase):
    """Record successful writes without duplicating post bodies or admin credentials."""

    __tablename__ = "exchange_social_requests"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    intent: Mapped[str] = mapped_column(String(64))
    result: Mapped[int] = mapped_column(BigInteger)
