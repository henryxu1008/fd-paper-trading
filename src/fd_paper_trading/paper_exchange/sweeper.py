"""Match resting orders and settle open positions without a browser session."""

import asyncio
import logging
from contextlib import suppress

from sqlalchemy import or_, select

from ..persistence.models import User
from . import inbox
from .copying import Copier, active
from .leaders import STEP
from .models import CopyPlan, PriceAlert, Trade
from .service import ACTIVE, Exchange

log = logging.getLogger(__name__)


class ExchangeSweeper:
    def __init__(self, app):
        self.app = app
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._run(), name="local-exchange")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    async def sweep(self) -> None:
        factory = self.app.state.db.session_factory
        now = self.app.state.exchange_clock()
        due = select(CopyPlan.user_id).join(User, User.id == CopyPlan.user_id).where(
            User.is_active, CopyPlan.status != "STOPPED",
            or_(CopyPlan.status.in_(("EXITING", "SELLING")), CopyPlan.stop_pct.is_not(None),
                CopyPlan.take_pct.is_not(None),
                (CopyPlan.status == "RUNNING") & (CopyPlan.last_bar < now - now % STEP)),
        )
        async with factory() as session:
            copying = set(await session.scalars(due))
            watching = set(await session.scalars(select(PriceAlert.user_id).distinct()))
            owners = watching.union(copying, await session.scalars(
                select(Trade.user_id).where(Trade.status.in_(ACTIVE)).distinct()))
        # Bound write concurrency independently of the number of active wallets.
        slots = asyncio.Semaphore(4)

        async def settle(owner):
            try:
                async with slots, factory() as session:
                    exchange = Exchange(session, owner, self.app.state.exchange_clock, self.app.state.exchange_tape)
                    wallet, timestamp, _ = await exchange.synchronize()
                    if owner in watching:
                        await inbox.advance(exchange, timestamp)
                    if owner in copying:
                        copier = Copier(exchange, wallet, timestamp)
                        for plan in await active(exchange):
                            await copier.advance(plan)
                    await session.commit()
            except Exception:
                log.exception("Could not settle a local exchange wallet")

        await asyncio.gather(*(settle(owner) for owner in owners))

    async def _run(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception:
                log.exception("Could not read outstanding paper orders")
            await asyncio.sleep(self.app.state.exchange_tape.tick)
