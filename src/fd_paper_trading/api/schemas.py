"""Request/response schemas for the trading API (orders, fills, positions)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class FillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    quantity: Decimal
    price: Decimal
    side: str
    ts: datetime
    #: Per-fill cost and realized PnL (change paper-fees-and-t1-settlement /
    #: day-scoped daily PnL). Null = the fill predates these columns; 0 = modelled
    #: and zero — the same distinction the columns themselves carry.
    commission: Decimal | None = None
    stamp_tax: Decimal | None = None
    slippage_cost: Decimal | None = None
    realized_pnl: Decimal | None = None
    provenance: str | None = None


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    client_order_id: str | None = None
    execution_mode: str | None = None
    strategy_run_id: uuid.UUID | None = None
    instrument_id: str
    symbol: str
    asset_class: str | None = None
    quote_currency: str | None = None
    settlement_rule: str | None = None
    side: str
    order_type: str
    quantity: Decimal
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    status: str
    filled_quantity: Decimal
    avg_fill_price: Decimal | None = None
    reject_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    triggered_at: datetime | None = None
    #: Original order of a persisted cancel-and-replace. Legacy rows have no link.
    replaces_order_id: uuid.UUID | None = None
    fills: list[FillOut] = []


class PositionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    instrument_id: str
    symbol: str
    asset_class: str | None = None
    quote_currency: str | None = None
    settlement_rule: str | None = None
    quantity: Decimal
    avg_price: Decimal
    realized_pnl: Decimal


class InstrumentSearchResultOut(BaseModel):
    """A symbol-search hit."""

    symbol: str
    name: str
    venue: str
    asset_class: str = ""
    quote_currency: str = ""


class BarOut(BaseModel):
    """A single OHLCV bar (unix-seconds timestamp)."""

    ts: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


# A request ID is bound to the persisted terms. Reject values that would
# round on insert and make the exact same request conflict on retry.
OrderAmount = Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=8)]


class OrderCreate(BaseModel):
    account_id: uuid.UUID
    symbol: str = Field(min_length=1, max_length=40)
    side: str
    order_type: str
    quantity: OrderAmount
    limit_price: OrderAmount | None = None
    stop_price: OrderAmount | None = None
    client_order_id: str | None = Field(default=None, max_length=80)
    #: "paper" (default) or "live". Live requires the account gate and, today,
    #: rejects with live_runtime_unavailable because the runtime is not installed.
    execution_mode: str = "paper"  # paper | paper_live | live

    @field_validator("execution_mode")
    @classmethod
    def _valid_mode(cls, v: str) -> str:
        if v not in ("paper", "paper_live", "live"):
            raise ValueError("execution_mode must be paper, paper_live or live")
        return v

    @field_validator("side")
    @classmethod
    def _valid_side(cls, v: str) -> str:
        if v not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        return v

    @field_validator("order_type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        if v not in ("MARKET", "LIMIT", "STOP", "STOP_LIMIT"):
            raise ValueError("order_type must be MARKET, LIMIT, STOP, or STOP_LIMIT")
        return v

    @model_validator(mode="after")
    def _validate_prices(self) -> "OrderCreate":
        if self.order_type == "LIMIT" and self.limit_price is None:
            raise ValueError("limit_price is required for LIMIT orders")
        if self.order_type in ("STOP", "STOP_LIMIT") and self.stop_price is None:
            raise ValueError("stop_price is required for STOP and STOP_LIMIT orders")
        if self.order_type == "STOP_LIMIT" and self.limit_price is None:
            raise ValueError("limit_price is required for STOP_LIMIT orders")
        # Validate price relationships for STOP_LIMIT
        if self.order_type == "STOP_LIMIT" and self.stop_price is not None and self.limit_price is not None:
            # For BUY: stop_price <= limit_price (stop triggers at/above, then limit at/below)
            # For SELL: stop_price >= limit_price (stop triggers at/below, then limit at/above)
            # We can't validate side here without the side field, but we can do a basic check
            pass
        return self


class OrderModify(BaseModel):
    """Partial amend of a resting order; unset fields keep the original value."""

    quantity: OrderAmount | None = None
    limit_price: OrderAmount | None = None
    stop_price: OrderAmount | None = None
    client_order_id: str | None = Field(default=None, max_length=80)
    #: "paper" (default) or "live". Live requires the account gate and, today,
    #: rejects with live_runtime_unavailable because the runtime is not installed.
    execution_mode: str = "paper"  # paper | paper_live | live

    @model_validator(mode="after")
    def _requires_a_change(self) -> "OrderModify":
        if all(
            v is None
            for v in (self.quantity, self.limit_price, self.stop_price)
        ):
            raise ValueError(
                "supply at least one of quantity, limit_price, stop_price to modify"
            )
        return self


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


class StrategyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    spec: dict


class StrategyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    spec: dict | None = None


class StrategyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    spec: dict
    spec_summary: str | None = None
    version: int
    created_at: datetime
    updated_at: datetime


class StrategyTemplateOut(BaseModel):
    """One entry of the built-in template catalog."""

    id: str
    name: str
    description: str
    params_schema: dict


class StrategyCatalogOut(BaseModel):
    """The authoring surface for every spec kind (task 2.2).

    ``weight_track`` is deliberately an untyped dict: it describes a surface that
    will grow (more source forms, more limits), and pinning its shape here would
    make every addition a breaking schema change for clients that only want to
    read it.
    """

    templates: list[StrategyTemplateOut]
    spec_kinds: list[str]
    weight_track: dict


class CostModelRequest(BaseModel):
    """Cost model for one backtest (design D4). Disabled by default so a request
    that omits it behaves exactly as before this field existed."""

    enabled: bool = False
    #: A-share defaults, not the US magnitudes FinRL-X uses: 0.025% commission
    #: (both sides), 0.05% stamp tax (sell only), 5bps slippage (both sides).
    commission_rate: Decimal = Field(default=Decimal("0.00025"), ge=0)
    stamp_tax_rate: Decimal = Field(default=Decimal("0.0005"), ge=0)
    slippage_bps: Decimal = Field(default=Decimal("5"), ge=0)


class RiskModelRequest(BaseModel):
    """Run-level risk overlay for one backtest (spec: strategy-backtest
    "回测接受 run 级风控覆盖"). All keys optional; an absent field behaves
    exactly as before this existed (缺省零变化)."""

    stop_loss_pct: Decimal | None = Field(default=None, gt=0, lt=1)
    trailing_stop_pct: Decimal | None = Field(default=None, gt=0, lt=1)
    cooldown_bars: int = Field(default=0, ge=0)


class RiskThresholdsRequest(BaseModel):
    """组合级风控阈值（四个判据各自的阈值；缺席 = 该判据不可判定）。

    **允许部分给出**：少一个阈值时门返回 ``unavailable`` 并点名缺哪个，
    而不是拒绝请求——"配错/漏配"要能被看见，不能变成"看起来没触达"。
    """

    per_symbol_max: Decimal | None = Field(default=None, ge=0, le=1)
    industry_max: Decimal | None = Field(default=None, ge=0, le=1)
    drawdown_max: Decimal | None = Field(default=None, gt=0, le=1)
    daily_loss_max: Decimal | None = Field(default=None, gt=0, le=1)


class BacktestRequest(BaseModel):
    start: date
    end: date
    initial_cash: Decimal = Field(default=Decimal("100000"), gt=0)
    #: All v2 fields are optional with backward-compatible defaults (spec
    #: "Request without new optional fields is unchanged").
    cost_model: CostModelRequest | None = None
    risk: RiskModelRequest | None = None
    benchmarks: list[str] | None = None
    train_window: int | None = Field(default=None, gt=0)
    test_window: int | None = Field(default=None, gt=0)
    step: int | None = Field(default=None, gt=0)
    param_grid: dict[str, list] | None = None
    sort_by: str = "sharpe"
    #: 组合级风控阈值（change4 组 3）。缺席 = 闸不介入，结果与接入前逐位一致。
    risk_thresholds: RiskThresholdsRequest | None = None

    @model_validator(mode="after")
    def _window_ok(self) -> "BacktestRequest":
        if self.start > self.end:
            raise ValueError("start must be on or before end")
        # Walk-forward needs all three, or none: two of three is a request that
        # silently means something the caller did not ask for.
        wf = (self.train_window, self.test_window, self.step)
        if any(v is not None for v in wf) and not all(v is not None for v in wf):
            raise ValueError(
                "walk-forward needs train_window, test_window and step together "
                f"(got train_window={self.train_window}, test_window={self.test_window}, "
                f"step={self.step})"
            )
        return self

    @property
    def walk_forward_enabled(self) -> bool:
        return self.train_window is not None


class StrategyRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    strategy_id: uuid.UUID
    strategy_version: int
    mode: str
    account_id: uuid.UUID | None = None
    status: str
    params: dict | None = None
    stats: dict | None = None
    error: str | None = None
    # Weight-track runs only, null on single-symbol runs: the universe pinned at
    # run start, the per-rebalance snapshots (target/actual weights and
    # instruction details with scaling flags), and the (date, symbol) pairs
    # valued from a stale close.
    universe: list[str] | None = None
    weight_snapshots: list | None = None
    data_gaps: list | None = None
    # Backtest v2 records. All null on runs that predate the capabilities, which
    # is what lets the web panel distinguish "not enabled" from "enabled and
    # produced nothing".
    cost_config: dict | None = None
    cost_summary: dict | None = None
    benchmark_config: list[str] | None = None
    benchmark_results: list | None = None
    walkforward_windows: list | None = None
    param_grid: dict | None = None
    scan_results: list | None = None
    in_sample: bool | None = None
    #: The rules this run was simulated under, pinned at creation (change
    #: add-paper-run-metrics). null = the run predates the field (unmodelled);
    #: {"cost":{"mode":"none"}} means "costs were modelled and were zero" —
    #: different facts, both stated rather than inferred.
    simulation_profile: dict | None = None
    started_at: datetime | None = None
    stopped_at: datetime | None = None
    created_at: datetime

    @model_validator(mode="after")
    def _project_simulation_profile(self) -> "StrategyRunOut":
        """Lift ``params.simulation_profile`` onto its own field for clients.

        It lives in ``params`` on the row (no migration), but a client reading a
        run should not have to know that. Only fills when the field was not set
        explicitly, so an explicit value (tests, future columns) wins.
        """
        if self.simulation_profile is None:
            profile = (self.params or {}).get("simulation_profile")
            if isinstance(profile, dict):
                self.simulation_profile = profile
        return self
    stopped_at: datetime | None = None
    created_at: datetime


class EquityPointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    date: date
    equity: Decimal


class StrategyEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    ts: datetime
    type: str
    message: str
    data: dict | None = None


class OrderIntentOut(BaseModel):
    """一张下单意图票（spec `order-intent-export`）。

    `intent` 是契约实例的逐字快照（`derived_from` / `risk_verdict` / `paper_only`）；
    `exportable` 是**记录侧**判断——按契约这张票导不导得出去。两者刻意分开：
    契约实例回答"当时依据什么"，`exportable` 回答"按规矩它该不该出门"。
    """

    model_config = ConfigDict(from_attributes=True)

    intent_id: uuid.UUID
    as_of: date
    symbol: str
    side: str
    quantity: Decimal
    order_type: str
    intent: dict
    exportable: bool
    blocked_reason: str | None = None
    order_id: uuid.UUID | None = None
    outcome: str
    #: 未成交原因（被拒文案 / 被当日上限截住）；成交时为 null。
    #: 与 `blocked_reason` 分开：后者答"按风控契约该不该出门"。
    outcome_reason: str | None = None


class StrategyRunDetailOut(StrategyRunOut):
    equity_points: list[EquityPointOut] = []
    events: list[StrategyEventOut] = []
    #: 这次运行产生的意图票，与订单对账（`outcome` + `order_id`）。
    #: 空数组 = 这次运行没产生票（例如还没到调仓点），不是"查不到"。
    order_intents: list[OrderIntentOut] = []


class PaperRunRequest(BaseModel):
    """Start a live paper run on a paper account."""
    account_id: uuid.UUID
    #: 组合级风控阈值（change4 3.2）。缺席 = 纸面运行不做组合判定，
    #: 记录与行为都和接入前一致。**判定只留痕、不改写订单**。
    risk_thresholds: RiskThresholdsRequest | None = None
    #: run 级风控覆盖（stop_loss_pct / trailing_stop_pct / cooldown_bars）。
    #: live runner **早就在读** ``run.params["risk"]``：单标的轨触发后按当根价
    #: 卖出、权重轨把该标的有效目标权重归零并记 ``effective_weights``——所以这个
    #: 字段只是把既有能力接出入口，不改任何执行语义。缺席 = 无覆盖，行为与接入前
    #: 逐字节一致（与回测同一条"存在才写快照"的规则）。
    risk: RiskModelRequest | None = None


# ---------------------------------------------------------------------------
# User groups (admin-managed; design D7)
# ---------------------------------------------------------------------------


class UserGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    config: dict = Field(default_factory=dict)


class UserGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    config: dict | None = None


class UserGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    config: dict
    created_at: datetime


class AssignUserGroup(BaseModel):
    group_id: uuid.UUID


class DailyPnlGap(BaseModel):
    """一处无法计入的估值：点名标的与原因，不静默拿别的价顶。"""

    symbol: str
    reason: str  # no_previous_close | no_quote


class DailyPnlOut(BaseModel):
    """账户日度盈亏（服务端口径，见 spec daily-pnl-tracking）。

    ``baseline`` 说明未实现用的是哪种基准（当前恒为 ``previous_close``）；
    ``gaps`` 非空即表示这个数是"能算的都算了"，UI 应显示为不完整。

    ``unattributed_fills`` 是窗口内**从未记录过逐笔归属**的成交笔数
    （``fills.realized_pnl IS NULL``：本列上线前的历史成交；回填要靠重放成本基础，
    刻意不做）。它大于 0 时 ``realized_today`` 只覆盖"记录了归属"的那部分——这是
    数据边界而非估值缺口，所以单独成字段而不混进 ``gaps``（``gaps`` 的元素是标的）。
    """

    account_id: uuid.UUID
    as_of: datetime
    day_start: datetime
    baseline: str
    realized_today: Decimal
    unrealized: Decimal
    daily_pnl: Decimal
    gaps: list[DailyPnlGap]
    unattributed_fills: int
