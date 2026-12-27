"""Single-level invitations, practice rewards and opt-in weekly contests."""

import secrets
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Numeric, String, and_, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import assets
from .catalogue import DAY
from .activity_settings import switches
from .ledger_facts import FILLS
from .models import Entry
from .rules import ZERO, cash, number

WEEK = 7 * DAY
RATE = Decimal("0.10")
MILESTONES = {"first_fill": (1, Decimal("5")), "three_days": (3, Decimal("20"))}


def code() -> str:
    return secrets.token_hex(6).upper()


class Membership(ExchangeBase):
    __tablename__ = "exchange_members"
    __table_args__ = (CheckConstraint("user_id <> inviter_id"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    invite: Mapped[str] = mapped_column(String(12), unique=True, default=code)
    inviter_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id), index=True)


class Contestant(ExchangeBase):
    __tablename__ = "exchange_contestants"

    week: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    # A new anonymous identity per season. Never publish a referral code or user ID.
    nickname: Mapped[str] = mapped_column(String(12), default=code)
    sequence: Mapped[int] = mapped_column(BigInteger)
    joined: Mapped[int] = mapped_column(BigInteger)


async def accept_invite(db: AsyncSession, user: User, invitation: str) -> None:
    inviter = await db.scalar(select(User.id).join(Membership, Membership.user_id == User.id)
                              .where(Membership.invite == invitation.upper(), User.is_active))
    if not inviter or inviter == user.id:
        raise APIError("invalid_referral", "Unknown or inactive invitation")
    db.add(Membership(user_id=user.id, inviter_id=inviter))


async def rewards(db: AsyncSession, uid: UUID) -> dict:
    # All calculations use immutable rows. Resets, reversals of open orders and
    # deposits cannot create commission or erase previous payouts.
    invites = select(Membership.user_id).where(Membership.inviter_id == uid)
    invited = await db.scalar(select(func.count()).select_from(invites.subquery()))
    fees, active = (await db.execute(select(
        func.coalesce(func.sum(Entry.fee), ZERO), func.count(func.distinct(Entry.user_id)),
    ).where(Entry.user_id.in_(invites), Entry.kind.in_(FILLS), Entry.fee > 0))).one()
    days = await db.scalar(select(func.count(func.distinct(Entry.occurred_at // DAY)))
                           .where(Entry.user_id == uid, Entry.kind.in_(FILLS)))
    reward = Entry.detail["reward"].astext
    paid = dict((await db.execute(select(
        reward, func.sum(cast(Entry.detail["funding_change"].astext, Numeric)),
    ).where(Entry.user_id == uid, Entry.kind == "DEPOSIT", reward.is_not(None)).group_by(reward))).all())
    earned = cash(fees * RATE)
    referral_paid = paid.get("referral", ZERO)
    return {
        "invited": invited, "active": active, "rate": number(RATE), "earned": number(earned),
        "claimed": number(referral_paid), "available": number(max(ZERO, earned - referral_paid)),
        "days": days, "tasks": [
            {"id": key, "goal": goal, "reward": number(amount), "claimed": key in paid,
             "available": days >= goal and key not in paid}
            for key, (goal, amount) in MILESTONES.items()
        ],
    }


async def overview(exchange) -> dict:
    db, uid = exchange.session, exchange.user_id
    member = await db.get(Membership, uid)
    if not member:
        await db.execute(insert(Membership).values(user_id=uid).on_conflict_do_nothing(index_elements=[Membership.user_id]))
        await db.commit()
        member = await db.get(Membership, uid)
    return {"code": member.invite, **await rewards(db, uid)}


async def claim(exchange, wallet, key: str, now: int) -> Entry:
    # Exchange.execute holds the same wallet lock used by trading, and records
    # request_id plus intent. A retry can never spend the same entitlement twice.
    if not (await switches(exchange.session)).claims_open:
        raise APIError("claims_closed", "Reward claims are paused", 409)
    status = await rewards(exchange.session, exchange.user_id)
    amount = status["available"] if key == "referral" else next(
        (t["reward"] for t in status["tasks"] if t["id"] == key and t["available"]), "0",
    )
    if Decimal(amount) <= 0:
        raise APIError("no_reward", "No unclaimed reward", 409)
    entry = await assets.move(exchange, wallet, {"operation": "deposit", "amount": amount}, now)
    entry.detail = {**entry.detail, "reward": key}
    return entry


def week_start(ts: int) -> int:
    # Unix epoch was a Thursday. Weeks start on Monday at 00:00 UTC.
    return (ts + 3 * DAY) // WEEK * WEEK - 3 * DAY


async def enroll(exchange, expected_week: int) -> None:
    wallet, now, _ = await exchange.synchronize()
    if not (await switches(exchange.session)).enrollment_open:
        raise APIError("enrollment_closed", "New weekly enrollments are paused", 409)
    if expected_week != week_start(now):
        raise APIError("season_changed", "Refresh the new season", 409)
    await exchange.session.execute(insert(Contestant).values(
        user_id=exchange.user_id, week=expected_week, sequence=wallet.sequence, joined=now,
    ).on_conflict_do_nothing())
    await exchange.session.commit()


async def standings(exchange, previous: bool) -> dict:
    week = week_start(exchange.clock()) - (WEEK if previous else 0)
    # The sequence boundary also excludes trades opened before enrollment on
    # the same tick. Only this user's settled perpetual lots have both records.
    opened, exited = aliased(Entry), aliased(Entry)
    scores = (
        select(Contestant.user_id, func.count().label("exits"),
               func.sum(cast(exited.detail["realized_pnl"].astext, Numeric)).label("net"),
               func.sum(cast(exited.detail["collateral"].astext, Numeric)).label("margin"))
        .join(opened, and_(opened.user_id == Contestant.user_id, opened.kind == "OPEN",
                           opened.sequence > Contestant.sequence, opened.occurred_at >= Contestant.joined))
        .join(exited, and_(exited.user_id == opened.user_id, exited.trade_id == opened.trade_id,
                           exited.sequence > opened.sequence, exited.occurred_at < week + WEEK,
                           exited.detail["realized_pnl"].astext.is_not(None)))
        .where(Contestant.week == week).group_by(Contestant.user_id)
    ).subquery()
    pct = scores.c.net * 100 / func.nullif(scores.c.margin, 0)
    score = func.round(pct, 4).desc().nulls_last()
    ranked = (
        select(Contestant.nickname, Contestant.user_id, Contestant.joined, scores.c.exits,
               func.round(pct, 4).label("score"),
               func.rank().over(order_by=score).label("rank"),
               func.row_number().over(order_by=(score, Contestant.joined, Contestant.nickname)).label("position"),
               func.count().over().label("participants"))
        .join(User, Contestant.user_id == User.id).outerjoin(scores, scores.c.user_id == Contestant.user_id)
        .where(Contestant.week == week, User.is_active)
    ).subquery()
    db, uid = exchange.session, exchange.user_id
    # The top 30 and the participant's own result must reflect one snapshot.
    board = select(ranked).where((ranked.c.position <= 30) | (ranked.c.user_id == uid)).order_by(ranked.c.position)
    rows = (await db.execute(board)).all()
    mine = next((r for r in rows if r.user_id == uid), None)

    def public(row):
        return {"nickname": row.nickname, "score": number(row.score), "exits": row.exits or 0,
                "rank": row.rank if row.score is not None else None, "mine": row.user_id == uid}

    return {"week": week, "end": week + WEEK, "participants": rows[0].participants if rows else 0,
            "mine": public(mine) if mine else None, "leaders": [public(r) for r in rows[:30] if r.score is not None]}
