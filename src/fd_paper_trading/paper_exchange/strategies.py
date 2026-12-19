"""Private, interpreted templates and explicitly published simulated signals."""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..api.errors import APIError
from ..persistence.models import User
from ..strategy.ctx import StrategyContext
from ..strategy.spec import TemplateSpec
from ..strategy.templates import CATALOG, make_evaluator
from .catalogue import DAY, PAIRS, QUANTITY_STEP, SPOT_FEE
from .leaders import STEP, WINDOW, completed_bars, replay_score, required_bars
from .models import CopyPlan, Publication
from .rankings import with_performance
from .rules import ZERO, number
from .social_models import Item, Profile
from .tape import Tape

SYMBOLS = tuple(s for s, pair in PAIRS.items() if pair.category == "crypto")
SCAN_LIMIT = 24
PARAM_LIMITS = {
    name: {
        key: {
            **param,
            **({"minimum": float(QUANTITY_STEP), "maximum": 999_999_999} if key == "quantity" else {}),
            **({"maximum": 60} if param["type"] == "integer" else {}),
        }
        for key, param in definition.params_schema["properties"].items()
    } for name, definition in CATALOG.items()
}


def catalog() -> dict:
    return {
        "templates": [{"id": key, "params": params} for key, params in PARAM_LIMITS.items()],
        "symbols": list(SYMBOLS), "interval": STEP, "days": WINDOW // DAY, "fee": number(SPOT_FEE),
        "scan_limit": SCAN_LIMIT,
    }


def validate(intent: dict) -> TemplateSpec:
    # Only the built-in interpreter is allowed here. Never accept source or a
    # polymorphic spec from a venue client.
    try:
        spec = TemplateSpec(kind="template", symbol=intent["symbol"], template=intent["template"],
                            params=intent["params"])
    except ValueError:
        raise APIError("invalid_strategy", "Check the template and its parameters") from None
    limits = PARAM_LIMITS[spec.template]
    if (spec.symbol not in SYMBOLS or Decimal(intent["budget"]) < 10
            or any(value > limits[key]["maximum"] for key, value in spec.params.items())
            or Decimal(str(spec.params["quantity"])) % QUANTITY_STEP):
        raise APIError("invalid_strategy", "Check the symbol, parameters, lot size and budget")
    return spec


async def backtests(tape: Tape, specs: list[TemplateSpec], budget: Decimal, end: int) -> dict:
    """Same symbol and closed window for all rows, including ordinary one-off tests."""
    longest = max(specs, key=lambda spec: required_bars(spec, end))
    bars = await completed_bars(tape, longest, end)
    if not bars:
        raise APIError("feed_stale", "Waiting for completed candles", 409)
    for spec in specs:
        size = Decimal(str(spec.params["quantity"])) * bars[-1].close
        if size < 1 or size * (1 + SPOT_FEE) > budget:
            raise APIError("invalid_strategy", "Choose a size worth at least 1 USDT within the budget including fees")

    async def run():
        # Extra DCA warm-up bars can generate purchases. Trim each slice to
        # exactly the UTC-aligned prefix used by that individual replay.
        return [await replay_score(spec, bars[-required_bars(spec, end):], budget) for spec in specs]

    rows = await asyncio.to_thread(lambda: asyncio.run(run()))
    return {"rows": rows, "start": end - WINDOW, "end": end, "interval": STEP,
            "initial": number(budget), "fee": number(SPOT_FEE), "source": tape.name}


async def backtest(tape: Tape, intent: dict, end: int) -> dict:
    results = await backtests(tape, [validate(intent)], Decimal(intent["budget"]), end)
    [row] = results.pop("rows")
    return {**results, **row}


async def signal(tape: Tape, plan: CopyPlan, end: int) -> Decimal | None:
    """Return a signed order size, zero for no action, None for an incomplete series.

    Use actual wallet inventory, never the ending balance of a rolling replay.
    Earlier bars warm up the evaluator only. No catch-up orders after a restart.
    """
    spec = TemplateSpec(kind="template", symbol=plan.symbol,
                        template=plan.spec["template"], params=plan.spec["params"])
    bars = await completed_bars(tape, spec, end)
    if not bars:
        return None
    # SMA and MACD need only the prior indicator pair. DCA needs a UTC bar
    # counter, so let the template consume its aligned warmup and full window.
    evaluator = make_evaluator(spec.template, spec.params)
    start = 1 if spec.template == "dca" else len(bars) - 1
    for index in range(start, len(bars) + 1):
        ctx = StrategyContext(list(bars[:index]), plan.quantity, plan.cash)
        evaluator.on_bar(ctx)
    if not ctx.signals:
        return ZERO
    order = ctx.signals[0]
    return order.quantity if order.side == "BUY" else -order.quantity


def origin(plan: CopyPlan) -> str:
    return plan.spec["origin"] if plan.spec else "copy"


def metadata(plan: CopyPlan) -> dict:
    if not plan.spec:
        return {"origin": "copy"}
    data = {key: plan.spec[key] for key in ("origin", "template", "alias", "publication_id", "bot") if key in plan.spec}
    if plan.publication:
        data.update(alias=plan.publication.alias, publication_id=plan.publication.id)
    return data


def public_params(spec: dict) -> dict:
    return {name: value for name, value in spec["params"].items() if name != "quantity"}


def published():
    return select(
        Publication.id, Publication.alias, Publication.started_at, CopyPlan.symbol, CopyPlan.spec,
        CopyPlan.user_id, CopyPlan.last_bar,
        ((CopyPlan.quantity > 0) & (CopyPlan.status == "RUNNING")).label("holding"),
    ).select_from(Publication).join(CopyPlan, Publication.plan_id == CopyPlan.id).join(
        User, CopyPlan.user_id == User.id,
    ).where(User.is_active, CopyPlan.status.in_(("RUNNING", "SELLING")))


async def traders(
    db: AsyncSession, viewer: UUID, now: int, days: int | None = None, *, listings: set[str] | None = None,
) -> dict:
    # Only identifiers of public listings reach other users. Never return
    # account ids, private plan ids, position sizes, budgets or protection levels.
    counts = select(CopyPlan.leader, func.count().label("followers")).where(
        CopyPlan.status != "STOPPED", CopyPlan.spec["origin"].astext == "trader"
    ).group_by(CopyPlan.leader)
    query = published()
    if listings is not None:
        query = query.where(Publication.id.in_(listings))
        counts = counts.where(CopyPlan.leader.in_(listings))
    counts = counts.subquery()
    query = query.outerjoin(counts, counts.c.leader == Publication.id).add_columns(counts.c.followers)
    if days:
        # Do not link a public signal to a community identity unless its owner
        # has also consented to that specific link in a still-visible post.
        shared = select(Item.user_id).where(
            Item.user_id == CopyPlan.user_id, Item.publication_id == Publication.id,
            Item.post_id.is_(None), ~Item.withdrawn, ~Item.hidden,
        ).correlate(CopyPlan, Publication).exists()
        query = with_performance(query, now, days, listings=listings).outerjoin(
            Profile, (Profile.user_id == CopyPlan.user_id) & shared,
        ).add_columns(Profile.alias.label("social_author"))
    rows = await db.execute(query.order_by(Publication.started_at.desc(), Publication.id))
    return {"items": [
        {"id": r.id, "alias": r.alias, "symbol": r.symbol, "template": r.spec["template"],
         "params": public_params(r.spec), "started_at": r.started_at, "followers": r.followers or 0,
         "mine": r.user_id == viewer, "holding": r.holding,
         **({"performance": r.performance, "social_author": r.social_author} if days else {})} for r in rows
    ]}


async def source(db: AsyncSession, publication_id: str):
    # A concurrent withdrawal must serialize with the follower's decision/fill.
    # Never lock or mutate the other account's wallet.
    query = published().where(Publication.id == publication_id).with_for_update(read=True, of=Publication)
    return (await db.execute(query)).one_or_none()


async def publish(db: AsyncSession, plan: CopyPlan, alias: str, now: int, *, share_performance=False) -> dict:
    if origin(plan) != "strategy" or plan.status != "RUNNING" or plan.publication:
        raise APIError("copy_state", "Only an unpublished, running personal strategy can be listed", 409)
    ident = uuid4().hex
    result = await db.execute(insert(Publication).values(
        id=ident, alias=alias, plan_id=plan.id, started_at=now, share_performance=share_performance,
    ).on_conflict_do_nothing().returning(Publication.id))
    if result.scalar_one_or_none() is None:
        raise APIError("alias_taken", "Alias already in use", 409)
    return {"publication_id": ident, "alias": alias}


async def withdraw_all(db: AsyncSession, user_id: UUID) -> None:
    # Disable permanently revokes this opt-in, even on a rapid disable / enable.
    await db.execute(update(Item).where(Item.user_id == user_id, ~Item.withdrawn).values(withdrawn=True))
    await db.execute(delete(Publication).where(Publication.plan_id.in_(
        select(CopyPlan.id).where(CopyPlan.user_id == user_id)
    )))
