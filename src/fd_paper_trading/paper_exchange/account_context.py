"""Capabilities of the local exchange and its consistent authenticated read view."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import ARRAY, Uuid, any_, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Entry, Holding, Trade, Wallet
from .tape import Frame, Tape


# Fixed query shape for PostgreSQL private-read batches of varying sizes.
# Every execution supplies the users in that snapshot, never a cached result.
BATCH_OWNERS = any_(bindparam("owners", type_=ARRAY(Uuid)))


class AccountContext(Protocol):
    """Session, identity, time and market data shared by projections and handlers."""

    @property
    def session(self) -> AsyncSession: ...

    @property
    def user_id(self) -> UUID: ...

    @property
    def tape(self) -> Tape: ...

    def clock(self) -> int: ...

    def frame(self, symbol: str, now: int) -> Frame: ...


class WalletObserver(AccountContext, Protocol):
    async def _lock(self) -> tuple[Wallet, int]: ...


class LedgerWriter(AccountContext, Protocol):
    def _book(self, wallet: Wallet, trade: Trade | None, kind: str, amount: Decimal, ts: int,
              *, fee: Decimal | None = None, **facts) -> Entry: ...


class AssetWriter(LedgerWriter, Protocol):
    active_count: int

    async def _holding(self, symbol: str) -> Holding: ...

    async def _place(self, wallet: Wallet, intent: dict, now: int) -> Entry: ...


@dataclass(frozen=True)
class ReadView:
    """A snapshot has no methods for enrollment, commands or settlement."""

    session: AsyncSession
    user_id: UUID
    at: int
    tape: Tape

    def clock(self):
        return self.at

    def frame(self, symbol, now):
        return self.tape.frame(symbol, now)

    @classmethod
    async def snapshot(cls, db: AsyncSession, owner: UUID, clock, tape: Tape):
        # Use only at the start of a read endpoint. Session validation may take
        # a user lock or touch activity, so finish it before setting isolation.
        await db.rollback()
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        return cls(db, owner, clock(), tape)
