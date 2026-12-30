"""The automatic paper venue is isolated from the classic manual scenario wallet."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    ARRAY, BigInteger, CheckConstraint, ForeignKey, Index, Integer, Numeric, SmallInteger, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..persistence.base import ExchangeBase
from ..persistence.models import JSONB, User
from .catalogue import GRANT
from .trial_models import TrialChallenge as TrialChallenge

_CASH = Numeric(30, 8)
_PRICE = Numeric(28, 12)


class CandleRecord(ExchangeBase):
    """Closed bars, write once. Preserve decimal strings exactly across restarts."""

    __tablename__ = "exchange_candles"
    __table_args__ = (
        Index("ix_exchange_candles_revision", "source", "symbol", "timeframe", "revision"),
    )
    source: Mapped[str] = mapped_column(String(48), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    ts: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ohlcv: Mapped[list[str]] = mapped_column(JSONB)
    # Pre-V5.8 rows have no proven acquisition time or batch.
    revision: Mapped[int | None] = mapped_column(BigInteger)
    recorded_at: Mapped[int | None] = mapped_column(BigInteger)


class ResearchReport(ExchangeBase):
    __tablename__ = "exchange_research_reports"
    __table_args__ = (
        UniqueConstraint("user_id", "version"),
        UniqueConstraint("user_id", "request_id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    request_id: Mapped[UUID]
    created_at: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int]
    source: Mapped[str] = mapped_column(String(24))
    fingerprint: Mapped[str] = mapped_column(String(64))
    settings: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict] = mapped_column(JSONB)


class Following(ExchangeBase):
    """Private watch list of public demo strategies. No account or order access."""

    __tablename__ = "exchange_following"
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    leader: Mapped[str] = mapped_column(String(32), primary_key=True)


class Wallet(ExchangeBase):
    __tablename__ = "exchange_wallets"
    __table_args__ = (
        CheckConstraint("available >= 0", name="exchange_cash_nonnegative"),
        CheckConstraint("initial_usdt BETWEEN 1 AND 1000000", name="ck_wallet_initial_usdt"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    available: Mapped[Decimal] = mapped_column(_CASH)
    initial_usdt: Mapped[int] = mapped_column(Integer, default=int(GRANT), server_default=str(GRANT))
    sequence: Mapped[int] = mapped_column(BigInteger)
    # Per-wallet consumption of a displayed depth snapshot, bounded by the catalogue.
    liquidity: Mapped[dict | None] = mapped_column(JSONB)
    funding: Mapped[Decimal] = mapped_column(_CASH, server_default="0")
    net_flow: Mapped[Decimal] = mapped_column(_CASH, server_default="0")
    reset_at: Mapped[int] = mapped_column(BigInteger, server_default="0")

    def __init__(self, *, initial_usdt: int = int(GRANT), **fields):
        # Pure valuation and risk workloads also build transient wallets.
        # SQL column defaults only fire once an INSERT is executed.
        super().__init__(initial_usdt=initial_usdt, **fields)


class Holding(ExchangeBase):
    __tablename__ = "exchange_holdings"
    __table_args__ = (
        CheckConstraint("quantity >= locked AND locked >= 0", name="exchange_covered_sells"),
        CheckConstraint("cost_basis >= 0 AND (quantity > 0 OR cost_basis = 0)", name="exchange_basis"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    quantity: Mapped[Decimal] = mapped_column(_CASH)
    locked: Mapped[Decimal] = mapped_column(_CASH)
    # Exact remaining USDT debit. The rounded, quote-denominated average is for display.
    cost_basis: Mapped[Decimal] = mapped_column(_CASH)
    avg_price: Mapped[Decimal] = mapped_column(_PRICE)
    realized_pnl: Mapped[Decimal] = mapped_column(_CASH)


class Trade(ExchangeBase):
    __tablename__ = "exchange_trades"
    __table_args__ = (
        Index("ix_exchange_trade_active", "status", "user_id"),
        Index("ix_exchange_trade_history", "user_id", "created_at"),
        CheckConstraint("quantity > 0 AND collateral >= 0 AND fee >= 0", name="exchange_positive_trade"),
        CheckConstraint(
            "(product = 'spot' AND side IN ('BUY', 'SELL')) OR "
            "(product = 'futures' AND side IN ('LONG', 'SHORT') AND leverage BETWEEN 1 AND 100) OR "
            "(product = 'options' AND side IN ('CALL', 'PUT') AND expires_at IS NOT NULL)",
            name="exchange_valid_product",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"))
    symbol: Mapped[str] = mapped_column(String(16))
    product: Mapped[str] = mapped_column(String(12))
    side: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[Decimal] = mapped_column(_CASH)
    limit_price: Mapped[Decimal | None] = mapped_column(_PRICE)
    entry_price: Mapped[Decimal | None] = mapped_column(_PRICE)
    exit_price: Mapped[Decimal | None] = mapped_column(_PRICE)
    leverage: Mapped[int | None]
    strike: Mapped[Decimal | None] = mapped_column(_PRICE)
    collateral: Mapped[Decimal] = mapped_column(_CASH)
    fee: Mapped[Decimal] = mapped_column(_CASH)
    realized_pnl: Mapped[Decimal | None] = mapped_column(_CASH)
    created_at: Mapped[int] = mapped_column(BigInteger)
    checked_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int | None] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    plan: Mapped[dict | None] = mapped_column(JSONB)


class Entry(ExchangeBase):
    """One cash movement per command, including zero-value inventory holds."""

    __tablename__ = "exchange_entries"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_exchange_entry_request"),
        Index("ix_exchange_copy_receipts", "user_id", text("(detail->>'copy_id')"), "sequence",
              postgresql_where=text("trade_id IS NULL")),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    trade_id: Mapped[UUID | None] = mapped_column(ForeignKey("exchange_trades.id"))
    # Let the unit of work insert a new trade before its dependent entries.
    # Historical readers use explicit joins and must never lazy-load this link.
    trade: Mapped[Trade | None] = relationship(lazy="raise")
    request_id: Mapped[UUID | None]
    intent: Mapped[dict | None] = mapped_column(JSONB)
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(_CASH)
    balance: Mapped[Decimal] = mapped_column(_CASH)
    fee: Mapped[Decimal | None] = mapped_column(_CASH)
    occurred_at: Mapped[int] = mapped_column(BigInteger)
    # Immutable execution facts, even after quantity, margin or risk instructions change.
    detail: Mapped[dict | None] = mapped_column(JSONB)


class RecordedQuote(ExchangeBase):
    """Published executable samples for replay. Never reconstructed from OHLC bars."""

    __tablename__ = "exchange_quotes"
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)


class VenueConfig(ExchangeBase):
    __tablename__ = "exchange_venue"
    __table_args__ = (
        CheckConstraint("id = 1"),
        CheckConstraint("NOT trial_live_quotes OR (trial_mode AND source = 'local_synthetic')",
                        name="ck_trial_live_quotes"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    source: Mapped[str] = mapped_column(String(32))
    workspace_id: Mapped[UUID] = mapped_column(server_default=text("gen_random_uuid()"))
    trial_mode: Mapped[bool] = mapped_column(server_default=text("false"))
    trial_live_quotes: Mapped[bool] = mapped_column(server_default=text("false"))


class FillChannel(ExchangeBase):
    """An explicit, single-product grant. Never reuse its public ID after withdrawal."""

    __tablename__ = "exchange_fill_channels"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_fill_channel_request"),
        CheckConstraint("product IN ('spot','futures') AND after_sequence >= 0", name="ck_fill_channel_scope"),
        Index("uq_fill_channel_owner", "user_id", unique=True, postgresql_where=text("ended_at IS NULL")),
        Index("ix_fill_channel_latest", "started_at", "id", postgresql_where=text("ended_at IS NULL")),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"))
    request_id: Mapped[UUID]
    product: Mapped[str] = mapped_column(String(12))
    symbol: Mapped[str] = mapped_column(String(16))
    after_sequence: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[int] = mapped_column(BigInteger)
    ended_at: Mapped[int | None] = mapped_column(BigInteger)


class Publication(ExchangeBase):
    """Consent to share one funded template. A new opt-in gets a fresh public id."""

    __tablename__ = "exchange_publications"
    __table_args__ = (Index("uq_exchange_public_alias", text("lower(alias)"), unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_copy_plans.id"), unique=True)
    alias: Mapped[str] = mapped_column(String(20))
    share_performance: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    started_at: Mapped[int] = mapped_column(BigInteger)


# Keep the predicate literal in prepared archive queries, too. PostgreSQL
# cannot infer partial-index eligibility from a generic parameterized status.
ARCHIVED_STRATEGY = text("status = 'STOPPED' AND spec->>'origin' = 'strategy' AND spec ? 'params'")
ARCHIVED_TRADER = text("status = 'STOPPED' AND spec->>'origin' = 'trader'")


class CopyPlan(ExchangeBase):
    """One funded paper sleeve. Never borrows trading cash or manual inventory."""

    __tablename__ = "exchange_copy_plans"
    __table_args__ = (
        Index("uq_exchange_copy_active", "user_id", "leader", unique=True,
              postgresql_where=text("status <> 'STOPPED'")),
        Index("ix_exchange_strategy_archive", "user_id", "started_at", "id",
              postgresql_where=ARCHIVED_STRATEGY),
        Index("ix_exchange_trader_archive", "user_id", "started_at", "id",
              postgresql_where=ARCHIVED_TRADER),
        CheckConstraint("status IN ('RUNNING','PAUSED','SELLING','EXITING','STOPPED')"),
        CheckConstraint("budget > 0 AND cash >= 0 AND quantity >= 0 AND cost_basis >= 0"),
        CheckConstraint("quantity > 0 OR cost_basis = 0"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"))
    leader: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12))
    budget: Mapped[Decimal] = mapped_column(_CASH)
    fixed: Mapped[Decimal | None] = mapped_column(_CASH)
    stop_pct: Mapped[Decimal | None] = mapped_column(_CASH)
    take_pct: Mapped[Decimal | None] = mapped_column(_CASH)
    cash: Mapped[Decimal] = mapped_column(_CASH)
    quantity: Mapped[Decimal] = mapped_column(_CASH)
    avg_price: Mapped[Decimal] = mapped_column(_PRICE)
    cost_basis: Mapped[Decimal] = mapped_column(_CASH)
    realized_pnl: Mapped[Decimal] = mapped_column(_CASH)
    fees: Mapped[Decimal] = mapped_column(_CASH)
    fills: Mapped[int]
    started_at: Mapped[int] = mapped_column(BigInteger)
    last_bar: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str | None] = mapped_column(String(24))
    # Null on the original venue examples. Only template settings and signal
    # cursors belong here, never custom source or another account's identity.
    spec: Mapped[dict | None] = mapped_column(JSONB)
    # Private, bounded worker observations. These never participate in public
    # strategy specs, approval fingerprints, balances or scheduling decisions.
    diagnostics: Mapped[list[dict] | None] = mapped_column(JSONB)
    publication: Mapped[Publication | None] = relationship(lazy="joined")


class Balance(ExchangeBase):
    """Non-tradable teaching currencies held outside spendable USDT."""

    __tablename__ = "exchange_balances"
    __table_args__ = (CheckConstraint("amount >= 0"),)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"), primary_key=True)
    asset: Mapped[str] = mapped_column(String(8), primary_key=True)
    amount: Mapped[Decimal] = mapped_column(_CASH)


class EquityPoint(ExchangeBase):
    """One observed valuation per UTC hour, adjusted for external flows."""

    __tablename__ = "exchange_equity"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"), primary_key=True)
    hour: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    equity: Mapped[Decimal] = mapped_column(_CASH)
    pnl: Mapped[Decimal] = mapped_column(_CASH)


class MobileQuickPreference(ExchangeBase):
    """Ordered spot shortcuts. Amounts are canonical USDT strings, never order instructions."""

    __tablename__ = "exchange_mobile_quick"
    __table_args__ = (
        CheckConstraint("revision > 0"),
        CheckConstraint("cardinality(symbols) BETWEEN 1 AND 6"),
        CheckConstraint("cardinality(amounts) BETWEEN 1 AND 4"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)
    symbols: Mapped[list[str]] = mapped_column(ARRAY(String(12)))
    amounts: Mapped[list[str]] = mapped_column(ARRAY(String(12)))


class NotificationPreference(ExchangeBase):
    """Per-account filters. Permission and device opt-in stay on each device."""

    __tablename__ = "exchange_notification_preferences"
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)
    categories: Mapped[list[str]] = mapped_column(ARRAY(String(12)))
    quiet_start: Mapped[int | None] = mapped_column(SmallInteger)
    quiet_end: Mapped[int | None] = mapped_column(SmallInteger)


class Message(ExchangeBase):
    """A private event snapshot. Reading it never changes a trading entry."""

    __tablename__ = "exchange_messages"
    __table_args__ = (
        Index("ix_exchange_messages_user", "user_id", "id"),
        Index("ix_exchange_messages_unread", "user_id", "id", postgresql_where=text("read_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"))
    kind: Mapped[str] = mapped_column(String(24))
    category: Mapped[str] = mapped_column(String(12))
    occurred_at: Mapped[int] = mapped_column(BigInteger)
    read_at: Mapped[int | None] = mapped_column(BigInteger)
    detail: Mapped[dict] = mapped_column(JSONB)


class PriceAlert(ExchangeBase):
    """Only active alerts exist here. Firing atomically replaces an alert with a message."""

    __tablename__ = "exchange_alerts"
    __table_args__ = (
        UniqueConstraint("user_id", "symbol", "direction", "target"),
        CheckConstraint("direction IN ('above', 'below') AND target > 0"),
        Index("ix_exchange_alerts_replay", "symbol", "checked_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("exchange_wallets.user_id"))
    symbol: Mapped[str] = mapped_column(String(16))
    direction: Mapped[str] = mapped_column(String(5))
    target: Mapped[Decimal] = mapped_column(_PRICE)
    created_at: Mapped[int] = mapped_column(BigInteger)
    checked_at: Mapped[int] = mapped_column(BigInteger)
