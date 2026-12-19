"""Match resting orders and settle open positions without a browser session."""

import asyncio
import logging
from contextlib import suppress
from time import monotonic

from sqlalchemy import or_, select

from ..persistence.models import User
from . import inbox
from .copying import Copier, active
from .leaders import STEP
from .models import CopyPlan, PriceAlert, Publication, Trade
from .rules import ACTIVE
from .service import Exchange
from .strategies import origin

log = logging.getLogger(__name__)


class ExchangeSweeper:
    def __init__(self, app):
        self.app = app
        self.task: asyncio.Task | None = None
        self.last_cycle: dict | None = None
        self.failures = 0

    def start(self) -> None:
        self.task = asyncio.create_task(self._run(), name="local-exchange")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    async def _pending(self):
        factory = self.app.state.db.session_factory
        now = self.app.state.exchange_clock()
        follower = CopyPlan.spec["origin"].astext == "trader"
        withdrawn = ~select(Publication.id).where(Publication.id == CopyPlan.leader).exists()
        due = select(CopyPlan.user_id, follower).join(User, User.id == CopyPlan.user_id).where(
            User.is_active, CopyPlan.status != "STOPPED",
            or_(CopyPlan.status.in_(("EXITING", "SELLING")), CopyPlan.stop_pct.is_not(None),
                CopyPlan.take_pct.is_not(None), follower & withdrawn,
                (CopyPlan.status == "RUNNING") & (
                    (CopyPlan.spec["bot"].astext == "grid") | (CopyPlan.last_bar < now - now % STEP)
                )),
        )
        async with factory() as session:
            copying, followers = set(), set()
            for user_id, copies_user in await session.execute(due):
                (followers if copies_user else copying).add(user_id)
            watching = set(await session.scalars(select(PriceAlert.user_id).distinct()))
            owners = watching.union(copying, await session.scalars(
                select(Trade.user_id).where(Trade.status.in_(ACTIVE)).distinct()))
        return owners, watching, copying, followers

    async def sweep(self) -> tuple[int, int]:
        factory = self.app.state.db.session_factory
        owners, watching, copying, followers = await self._pending()
        # Bound write concurrency independently of the number of active wallets.
        slots = asyncio.Semaphore(4)
        failed = 0

        async def settle(owner, follow=False):
            nonlocal failed
            try:
                async with slots, factory() as session:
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
                    if automate:
                        copier = Copier(exchange, wallet, timestamp)
                        for plan in await active(exchange):
                            if (origin(plan) == "trader") == follow:
                                await copier.advance(plan)
                    await session.commit()
            except Exception:
                failed += 1
                log.exception("Could not settle a local exchange wallet")

        await asyncio.gather(*(settle(owner) for owner in owners))
        # Copy only committed decisions. Keep subscriber transactions separate
        # so reciprocal follows never lock two published strategies for writes.
        await asyncio.gather(*(settle(owner, follow=True) for owner in followers))
        return len(owners | followers), failed

    async def _run(self) -> None:
        while True:
            started = monotonic()
            try:
                wallets, failed = await self.sweep()
            except Exception:
                wallets, failed = None, 1
                log.exception("Could not read outstanding paper orders")
            self.failures += failed
            self.last_cycle = {
                "at": self.app.state.exchange_clock(), "wallets": wallets,
                "duration_ms": round((monotonic() - started) * 1000), "failures": failed,
            }
            await asyncio.sleep(self.app.state.exchange_tape.tick)
