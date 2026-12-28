"""Opt-in practice limits, derived from successful commands and realized fills."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Numeric, func, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from ..errors import APIError
from ..persistence.base import ExchangeBase
from ..persistence.models import User
from . import access, assets
from .catalogue import DAY
from .ledger_projection import realized_amount, settlement_gap
from .models import Entry, Trade
from .rules import ZERO, number
from .account_context import AccountContext
from .valuation import read_wallet


class Discipline(ExchangeBase):
    __tablename__ = "exchange_discipline"
    __table_args__ = (
        CheckConstraint("version > 0"),
        CheckConstraint("max_orders BETWEEN 1 AND 1000"),
        CheckConstraint("max_loss BETWEEN 0.01 AND 1000000000"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger)
    max_orders: Mapped[int | None]
    max_loss: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    cooldown_until: Mapped[int | None] = mapped_column(BigInteger)


def _adds_risk(intent: dict) -> bool:
    action = intent["action"]
    if action == "place":
        return intent["side"] != "SELL"  # Spot inventory is fully covered, including protective sells.
    if action == "asset":
        # Converting USDT to crypto enters the same spot book as a buy.
        return intent["operation"] == "convert" and intent["to_asset"] in assets.CRYPTO
    if action in ("copy_control", "strategy_portfolio"):
        return intent["operation"] == "resume"
    return action in {"copy_start", "strategy_start", "trader_copy", "bot_start"}


async def _usage(exchange: AccountContext, now: int) -> tuple[int, Decimal | None]:
    # Every resumed plan creates exactly one COPY_RESUME entry, even when a
    # portfolio command shares a single request_id. Count other commands only
    # on the receipt, so a partial order's slices do not count again.
    start = now - now % DAY
    command = (Entry.kind == "COPY_RESUME") | (Entry.request_id.is_not(None) & or_(
        Entry.kind.in_(("BUY", "OPEN", "PREMIUM", "COPY_START")),
        (Entry.kind == "HOLD") & (Trade.side != "SELL"),
    ))
    # Resetting practice funds starts a new review period, not a new UTC day.
    # Keep both sides of a reset, and omit plan-level PnL and cash transfers.
    facts = (
        select(command.label("command"), Entry.kind, realized_amount().label("net"))
        .select_from(Entry)
        .outerjoin(Trade, (Trade.user_id == Entry.user_id) & (Trade.id == Entry.trade_id))
        .where(Entry.user_id == exchange.user_id, Entry.occurred_at >= start, Entry.occurred_at < start + DAY)
    ).subquery().c
    query = select(
        func.count().filter(facts.command), func.coalesce(func.sum(facts.net), ZERO),
        settlement_gap(facts.kind, facts.net),
    )
    orders, pnl, gap = (await exchange.session.execute(query)).one()
    return orders, None if gap else pnl


def _blocked(policy: Discipline, now: int, orders: int, pnl: Decimal | None) -> list[str]:
    reasons = []
    if policy.cooldown_until and policy.cooldown_until > now:
        reasons.append("discipline_cooldown")
    if policy.max_orders is not None and orders >= policy.max_orders:
        reasons.append("discipline_orders")
    if policy.max_loss is not None:
        if pnl is None:
            reasons.append("discipline_evidence_gap")
        elif pnl <= -policy.max_loss:
            reasons.append("discipline_loss")
    return reasons


async def refusal(exchange: AccountContext, intent: dict, now: int) -> APIError | None:
    """Call with the wallet locked, after settlement and request replay checks."""
    if not _adds_risk(intent):
        return None
    policy = await exchange.session.get(Discipline, exchange.user_id, populate_existing=True)
    if policy is None:
        return None
    # Most wallets have no policy. Cooldown-only accounts need no ledger scan.
    orders, pnl = await _usage(exchange, now) if policy.max_orders or policy.max_loss else (0, ZERO)
    if intent["action"] == "strategy_portfolio":
        # _blocked checks the count immediately before one addition. Verify
        # the entire batch fits before accepting any part of it.
        orders += len(intent["plans"]) - 1
    # The command day follows the venue tick. A cooldown lasts whole seconds
    # even on the two-second synthetic tape.
    blocked = _blocked(policy, exchange.clock(), orders, pnl)
    if blocked:
        return APIError(blocked[0], "Personal practice limits prevent new exposure", 409)
    return None


async def snapshot(exchange: AccountContext, policy: Discipline | None = None) -> dict:
    if policy is None:
        policy = await exchange.session.get(Discipline, exchange.user_id) or Discipline(version=0)
    now = exchange.clock()
    start = now - now % DAY
    orders, pnl = await _usage(exchange, now)
    blocked = _blocked(policy, now, orders, pnl)
    return {
        "version": policy.version, "max_orders": policy.max_orders,
        "max_loss": format(policy.max_loss, ".2f") if policy.max_loss is not None else None,
        "cooldown_until": policy.cooldown_until if "discipline_cooldown" in blocked else None,
        "day_start": start, "day_end": start + DAY, "now": now,
        "orders": orders, "realized_pnl": number(pnl), "blocked": blocked,
    }


async def update(
    exchange: AccountContext, owner: User, request, version: int, *,
    max_orders: int | None = None, max_loss: Decimal | None = None, minutes: int | None = None,
) -> dict:
    # The interactive user lock serializes settings updates and first-wallet
    # creation. Take the shared wallet lock next to order this write against
    # commands, without creating a grant or executing orders on a settings page.
    await read_wallet(exchange)
    db = exchange.session
    policy = await db.get(Discipline, owner.id)
    if version != (policy.version if policy else 0):
        raise APIError("discipline_conflict", "Refresh the latest practice limits", 409)
    if policy is None:
        policy = Discipline(user_id=owner.id, version=0)
        db.add(policy)
    if minutes is None:
        policy.max_orders, policy.max_loss = max_orders, max_loss
        action = "discipline_update"
    else:
        now = exchange.clock()
        if policy.cooldown_until and policy.cooldown_until > now:
            raise APIError("discipline_cooldown", "The current break is still active", 409)
        policy.cooldown_until = now + minutes * 60
        action = "discipline_cooldown"
    policy.version += 1
    access.record(db, owner, request, action)
    result = await snapshot(exchange, policy)
    await db.commit()
    return result
