"""Match resting orders and settle open positions without a browser session."""

import asyncio
import logging
from contextlib import suppress

from sqlalchemy import select

from .models import Trade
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
        async with factory() as session:
            owners = (await session.scalars(
                select(Trade.user_id).where(Trade.status.in_(ACTIVE)).distinct()
            )).all()
        # Bound write concurrency independently of the number of active wallets.
        slots = asyncio.Semaphore(4)

        async def settle(owner):
            try:
                async with slots, factory() as session:
                    exchange = Exchange(session, owner, self.app.state.exchange_clock, self.app.state.exchange_tape)
                    await exchange.synchronize()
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
