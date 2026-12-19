"""Match resting orders and settle open positions without a browser session."""

import asyncio
import logging
from contextlib import suppress

from sqlalchemy import select

from .catalogue import TICK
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
        for owner in owners:
            try:
                async with factory() as session:
                    exchange = Exchange(session, owner, self.app.state.exchange_clock)
                    await exchange.synchronize()
                    await session.commit()
            except Exception:
                log.exception("Could not settle a local exchange wallet")

    async def _run(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception:
                log.exception("Could not read outstanding paper orders")
            await asyncio.sleep(TICK)
