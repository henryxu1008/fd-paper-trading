"""Match resting orders and settle open positions without a browser session."""

import asyncio
import logging

from sqlalchemy import BigInteger, func, literal, or_, select

from ..persistence.models import User
from . import inbox
from .copying import Copier, CopyQuoteChanged, active
from .leaders import STEP
from .models import CopyPlan, Entry, FillChannel, PriceAlert, Publication, Trade
from .rules import ACTIVE
from .service import Exchange
from .settlement_due import needs_tick
from .strategies import origin
from .tape import SYNTHETIC

log = logging.getLogger(__name__)
MAX_WORKERS = 4


async def _trade_owners(session, tape, now, owners):
    active = Trade.status.in_(ACTIVE)
    if tape is not SYNTHETIC:
        owners.update(await session.scalars(select(Trade.user_id).where(active).distinct()))
        return
    now -= now % tape.tick
    query = select(Trade.user_id, Trade.product, Trade.status, Trade.limit_price, Trade.symbol,
                   Trade.side, Trade.plan, Trade.checked_at).where(active)
    result = await session.stream(query.execution_options(yield_per=256))
    try:
        async for rows in result.partitions(256):
            for trade in rows:
                if trade.user_id not in owners and needs_tick(trade, now):
                    owners.add(trade.user_id)
            # Cooperate with the writer even when the driver has buffered
            # multiple partitions. A candidate is always read again under lock.
            if len(rows) == 256:
                await asyncio.sleep(0)
    finally:
        await result.close()


async def _dispatch(owners, settle):
    """Bound task and connection counts without a barrier every four wallets."""
    queue = iter(sorted(owners))

    async def run():
        for owner in queue:
            await settle(owner)

    async with asyncio.TaskGroup() as workers:
        for _ in range(min(MAX_WORKERS, len(owners))):
            workers.create_task(run())


async def _advance(copier: Copier, follow: bool) -> bool:
    """Serialize one portfolio's book consumption and isolate failed plan writes."""
    db = copier.exchange.session
    plans = await active(copier.exchange)
    # Exit work gets first access to remaining depth. Otherwise preserve the
    # deterministic start time and leader ordering of the active portfolio.
    plans.sort(key=lambda p: p.status not in ("EXITING", "SELLING"))
    failed = False
    for plan in plans:
        try:
            if (origin(plan) == "trader" or (plan.spec or {}).get("mode") == "fills") != follow:
                continue
            # The outer wallet lock stays held. SQLAlchemy flushes prior
            # settlement before SAVEPOINT and the plan's writes on release.
            async with db.begin_nested():
                await copier.advance(plan)
        except Exception as error:
            stale = isinstance(error, CopyQuoteChanged)
            if not stale:
                failed = True
                log.exception("Could not advance a local exchange plan")
            # Rollback expires changed ORM state. Explicitly reload both the
            # ledger sequence and consumed depth before the next plan runs.
            await db.refresh(copier.wallet)
            # Even a failed flush of private retry evidence must not undo
            # settlement or poison the next plan's transaction.
            try:
                async with db.begin_nested():
                    await db.refresh(plan)
                    copier.note(plan, "waiting", "FEED_STALE" if stale else "EXECUTION_RETRY")
            except Exception:
                log.exception("Could not record retry diagnostics for a local exchange plan")
    return failed


class ExchangeSweeper:
    def __init__(self, app):
        self.app = app

    async def _pending(self):
        factory = self.app.state.db.session_factory
        now = self.app.state.exchange_clock()
        channel = func.coalesce(CopyPlan.spec["mode"].astext == "fills", False)
        trader = CopyPlan.spec["origin"].astext == "trader"
        follower = trader | channel
        # Discovery stays off the wallet table. A backward probe of the
        # journal's (user_id, sequence) primary key sees only committed events.
        # Settlement rechecks the grant and authoritative cursor under lock.
        latest = (select(Entry.sequence).where(Entry.user_id == FillChannel.user_id)
                  .order_by(Entry.sequence.desc()).limit(1).correlate(FillChannel).scalar_subquery())
        current = select(FillChannel.id).where(
            FillChannel.id == CopyPlan.leader, FillChannel.ended_at.is_(None),
            CopyPlan.spec["cursor"] == func.to_jsonb(latest),
        ).exists()
        withdrawn = ~select(Publication.id).where(Publication.id == CopyPlan.leader).exists()
        due = select(CopyPlan.user_id, follower).join(User, User.id == CopyPlan.user_id).where(
            User.is_active, CopyPlan.status != "STOPPED",
            or_(CopyPlan.status.in_(("EXITING", "SELLING")),
                channel & ((CopyPlan.quantity > 0) | ~current),
                ~channel & (CopyPlan.stop_pct.is_not(None) | CopyPlan.take_pct.is_not(None)),
                trader & withdrawn,
                ~channel & (CopyPlan.status == "RUNNING") & (
                    (CopyPlan.spec["bot"].astext == "grid") | (CopyPlan.last_bar < now - now % STEP)
                    # Compare numeric JSON directly. A malformed schedule must
                    # not abort discovery for the entire venue with a cast error.
                    | (CopyPlan.spec["shadow"]["next_at"] <= func.to_jsonb(literal(now, BigInteger)))
                )),
        )
        async with factory() as session:
            copying, followers = set(), set()
            for user_id, copies_user in await session.execute(due):
                (followers if copies_user else copying).add(user_id)
            watching = set(await session.scalars(select(PriceAlert.user_id).distinct()))
            owners = watching.union(copying)
            await _trade_owners(session, self.app.state.exchange_tape, now, owners)
        return owners, watching, copying, followers

    async def sweep(self) -> tuple[int, int]:
        factory = self.app.state.db.session_factory
        owners, watching, copying, followers = await self._pending()
        failed = set()

        async def settle(owner, follow=False):
            try:
                async with factory() as session:
                    # The queue is only a hint. An operator may have disabled
                    # the owner since discovery. Serialize automatic decisions
                    # with account changes in the same user -> wallet order.
                    automate = follow or owner in copying
                    if automate:
                        automate = await session.scalar(select(User.is_active).where(
                            User.id == owner,
                        ).with_for_update(read=True))
                    exchange = Exchange(session, owner, self.app.state.exchange_clock, self.app.state.exchange_tape)
                    wallet, timestamp, _ = await exchange.synchronize()
                    if owner in watching and not follow:
                        await inbox.advance(exchange, timestamp)
                    if automate and await _advance(Copier(exchange, wallet, timestamp), follow):
                        failed.add(owner)
                    await session.commit()
            except Exception:
                failed.add(owner)
                log.exception("Could not settle a local exchange wallet")

        await _dispatch(owners, settle)
        # Copy only committed decisions. Keep subscriber transactions separate
        # so reciprocal follows never lock two published strategies for writes.
        await _dispatch(followers, lambda owner: settle(owner, follow=True))
        return len(owners | followers), len(failed)
