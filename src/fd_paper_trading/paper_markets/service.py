"""Local market authority shared by BTC execution, snapshots, and candles."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..api.errors import APIError
from ..paper_perpetual.models import ExerciseWallet
from ..persistence.repositories import AccountRepository
from .domain import (
    BTC, XAU, MARKS, TIMEFRAMES, Tick, aggregate_bars, decimal_cents, fixture_cents,
    gold_is_open, gold_last_minute, lookback_start, money, quote_state,
)
from .models import ExerciseMarketTick


class MarketAuthority:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self.session = session
        self.user_id = user_id

    def _query(self):
        return select(ExerciseMarketTick).where(ExerciseMarketTick.user_id == self.user_id)

    async def latest(self) -> ExerciseMarketTick | None:
        return await self.session.scalar(self._query().order_by(ExerciseMarketTick.id.desc()).limit(1))

    async def initialize(self, now: datetime, *, scenario: str | None = None) -> ExerciseMarketTick:
        current = await self.latest()
        if current is not None:
            return current
        if scenario is None:
            # Carry forward the prior version's last scenario without granting
            # funds in the catalogue or manufacturing a second price.
            scenario = await self.session.scalar(
                select(ExerciseWallet.scenario).where(ExerciseWallet.user_id == self.user_id)
            ) or "RESET"
        await self.session.execute(
            insert(ExerciseMarketTick)
            .values(user_id=self.user_id, event_key="initial", scenario=scenario,
                    price=MARKS[scenario], observed_at=now)
            .on_conflict_do_nothing(index_elements=[ExerciseMarketTick.user_id, ExerciseMarketTick.event_key])
        )
        current = await self.latest()
        if current is None:
            raise RuntimeError("Exercise market quote could not be initialized")
        return current

    async def scenario(self, now: datetime, request_id: str, value: str, old: str) -> ExerciseMarketTick:
        await self.initialize(now, scenario=old)
        tick = ExerciseMarketTick(
            user_id=self.user_id, event_key="scenario:" + request_id, scenario=value,
            price=MARKS[value], observed_at=now,
        )
        self.session.add(tick)
        await self.session.flush()
        return tick

    async def execution_quote(self, now: datetime) -> ExerciseMarketTick:
        tick = await self.latest()
        status = quote_state(_epoch(tick) if tick else None, int(now.timestamp()))
        if tick is None or status == "unavailable":
            raise APIError("quote_unavailable", "Open the exercise or choose a server scenario to obtain a quote", 409)
        if status == "stale":
            raise APIError("quote_stale", "Refresh the server scenario before trading", 409)
        return tick

    async def _at(self, epoch: int, maximum_id: int, *, before: bool = False) -> ExerciseMarketTick | None:
        from_time = datetime.fromtimestamp(epoch, UTC)
        time_guard = ExerciseMarketTick.observed_at < from_time if before else ExerciseMarketTick.observed_at <= from_time
        return await self.session.scalar(
            self._query().where(ExerciseMarketTick.id <= maximum_id, time_guard)
            .order_by(ExerciseMarketTick.observed_at.desc(), ExerciseMarketTick.id.desc()).limit(1)
        )

    async def bars(self, symbol: str, timeframe: str, limit: int, now: datetime) -> list[dict]:
        current = await self.initialize(now) if symbol == BTC else None
        latest = _epoch(current) if current is not None else gold_last_minute(int(now.timestamp()))
        start = lookback_start(symbol, timeframe, limit, latest)
        carry: Tick | None = None
        rows: tuple[Tick, ...] = ()
        if current is not None:
            previous = await self._at(start, current.id, before=True)
            carry = _tick(previous) if previous is not None else None
            records = (await self.session.scalars(
                self._query().where(
                    ExerciseMarketTick.id <= current.id,
                    ExerciseMarketTick.observed_at >= datetime.fromtimestamp(start, UTC),
                    ExerciseMarketTick.observed_at <= current.observed_at,
                ).order_by(ExerciseMarketTick.observed_at, ExerciseMarketTick.id)
            )).all()
            rows = tuple(_tick(row) for row in records)
        await self.session.commit()
        return await asyncio.to_thread(aggregate_bars, symbol, timeframe, limit, start, latest, rows, carry)

    async def catalogue(self, now: datetime) -> list[dict]:
        epoch = int(now.timestamp())
        btc = await self.initialize(now)
        then_btc = await self._at(_epoch(btc) - 86400, btc.id)
        btc_reference = then_btc.price if then_btc else decimal_cents(fixture_cents(BTC, _epoch(btc) - 86400))
        xau_at = gold_last_minute(epoch)
        xau = decimal_cents(fixture_cents(XAU, xau_at))
        xau_reference = decimal_cents(fixture_cents(XAU, gold_last_minute(xau_at - 86400)))
        items = [
            _summary(BTC, now, btc.price, _epoch(btc), btc_reference),
            _summary(XAU, now, xau, xau_at, xau_reference),
        ]
        await self.session.commit()
        return items


async def market_for_account(session: AsyncSession, user_id: UUID, account_id: UUID) -> MarketAuthority:
    owned = await AccountRepository(session).get_for_user(account_id, user_id, eager=False)
    if owned is None:
        raise APIError("not_found", "Account not found", 404)
    return MarketAuthority(session, user_id)


def _epoch(tick: ExerciseMarketTick) -> int:
    return int(tick.observed_at.timestamp())


def _tick(tick: ExerciseMarketTick) -> Tick:
    return Tick(_epoch(tick), int(tick.price * 100), tick.scenario)


def _summary(
    symbol: str, now: datetime, price: Decimal, observed_at: int, reference: Decimal,
) -> dict:
    btc = symbol == BTC
    epoch = int(now.timestamp())
    market_state = "open" if btc or gold_is_open(epoch) else "market_closed"
    state = quote_state(observed_at, epoch)
    change = (price / reference - 1) * 100
    return {
        "symbol": symbol, "name": "Bitcoin / Tether" if btc else "Gold / US Dollar",
        "base_currency": "BTC" if btc else "XAU", "quote_currency": "USDT" if btc else "USD",
        "mark_price": money(price), "change_24h_pct": format(change, ".3f"),
        "observed_at": observed_at, "source": "local_synthetic",
        "market_state": market_state, "quote_state": state, "can_trade": btc and state == "fresh",
        "timeframes": list(TIMEFRAMES),
    }
