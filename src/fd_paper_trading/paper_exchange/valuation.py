"""One owner, one quote per symbol, shared by wallet and hypothetical repricing."""

from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

from sqlalchemy import bindparam, select
from sqlalchemy.orm import Bundle

from ..errors import APIError
from . import assets, copying
from .catalogue import PAIRS
from .models import CopyPlan, Holding, Trade, Wallet
from .rules import ACTIVE, ZERO, cash, futures_value, option_payout
from .account_context import AccountContext
from .tape import Frame
from .timed_options import RETURN_KEY


@dataclass(frozen=True)
class Snapshot:
    wallet: Wallet
    trades: list[Trade]
    holdings: list[Holding]
    plans: list[CopyPlan]
    currencies: list[dict]
    frames: dict[str, Frame]

    def frame(self, symbol: str, now: int) -> Frame:
        """Risk and valuation use the same already captured quote."""
        return self.frames[symbol]


_OWNER = bindparam("wallet_owner")
_LOCK = (select(Wallet).where(Wallet.user_id == _OWNER)
         .with_for_update(read=True).execution_options(populate_existing=True))


async def read_wallet(exchange: AccountContext) -> Wallet | None:
    """The matching worker and commands take an exclusive lock on the same row."""
    return await exchange.session.scalar(_LOCK, {"wallet_owner": exchange.user_id})


def trade_query(owner: UUID):
    return select(Trade).where(Trade.user_id == owner, Trade.status.in_(ACTIVE))


def holding_query(owner: UUID):
    return select(Holding).where(Holding.user_id == owner, Holding.quantity > 0)


def contents(owner: UUID, *, joined_holdings=False):
    """Probe the same predicates as the detail reads, without loading empty collections."""
    return Bundle("contents",
                  trade_query(owner).exists().label("trades"),
                  (Holding.symbol.is_not(None) if joined_holdings else holding_query(owner).exists()).label("holdings"),
                  copying.active_query(owner).exists().label("plans"),
                  assets.balance_query(owner).exists().label("currencies"))


_TRADES = trade_query(_OWNER).order_by(Trade.created_at, Trade.id)
_HOLDINGS = holding_query(_OWNER).order_by(Holding.symbol)


async def snapshot(exchange: AccountContext, wallet: Wallet, now: int, *, present=None,
                   loaded_holdings: list[Holding] | None = None) -> Snapshot:
    """Call with the wallet locked. Capture all marks together after the last await."""
    trades, holdings, plans, currencies = [], [], [], []
    params = {"wallet_owner": exchange.user_id}
    if present is None or present.trades:
        trades = list(await exchange.session.scalars(_TRADES, params))
    if loaded_holdings is not None:
        holdings = loaded_holdings
    elif present is None or present.holdings:
        holdings = list(await exchange.session.scalars(_HOLDINGS, params))
    if present is None or present.plans:
        plans = await copying.active(exchange)
    if present is None or present.currencies:
        currencies = await assets.balances(exchange)
    symbols = {row.symbol for rows in (trades, holdings, plans) for row in rows}
    frames = {symbol: exchange.frame(symbol, now) for symbol in sorted(symbols)}
    return Snapshot(wallet, trades, holdings, plans, currencies, frames)


@dataclass(frozen=True)
class Valuation:
    marks: dict[str, Decimal]
    holdings: dict[str, Decimal]
    trades: dict[UUID, Decimal]
    plans: dict[UUID, Decimal]
    buckets: dict[str, Decimal]

    @property
    def equity(self) -> Decimal:
        return sum(self.buckets.values(), ZERO)


def evaluate(book: Snapshot, shocks: dict[str, Decimal] | None = None) -> Valuation:
    """Percentage shocks change marks only. No execution, settlement or plan signals."""
    marks = {symbol: frame.checked_mark() for symbol, frame in book.frames.items()}
    if shocks:
        for symbol, pct in shocks.items():
            # Preserve sub-tick hypothetical moves within the contract precision.
            projected = (marks[symbol] * (1 + pct / 100)).quantize(Decimal("1e-12"))
            if not ZERO < projected < 10**12:
                raise APIError("validation_error", "Scenario price outside the supported mark range", 422)
            marks[symbol] = projected
    holdings = {
        h.symbol: cash(h.quantity * marks[h.symbol] / PAIRS[h.symbol].quote_per_usdt)
        for h in book.holdings
    }
    plans = {
        p.id: copying.value(p, replace(book.frames[p.symbol], mark=marks[p.symbol]))
        for p in book.plans
    }
    trades = {}
    buckets = {
        "available": book.wallet.available, "funding_account": book.wallet.funding,
        "converted": sum((Decimal(row["value"]) for row in book.currencies), ZERO),
        "copy_value": sum(plans.values(), ZERO), "spot": sum(holdings.values(), ZERO),
        "reserved": ZERO, "futures": ZERO, "options": ZERO,
    }
    for t in book.trades:
        if t.status == "PENDING":
            # Pending sells already lock units in holdings, with zero cash collateral.
            value, bucket = t.collateral, "reserved"
        elif t.product == "futures":
            value, bucket = futures_value(t, marks[t.symbol]), "futures"
        elif RETURN_KEY in (t.plan or {}):
            value, bucket = t.collateral, "options"
        else:
            value, bucket = option_payout(t, marks[t.symbol]), "options"
        trades[t.id] = value
        buckets[bucket] += value
    return Valuation(marks, holdings, trades, plans, buckets)
