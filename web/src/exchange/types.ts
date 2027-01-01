export const categories = ["stock", "forex", "crypto", "commodities"] as const;
export const intervals = ["1m", "5m", "15m", "1h", "4h", "1d"] as const;
export type Category = typeof categories[number];
export type Interval = typeof intervals[number];
export type Product = "spot" | "futures" | "options";
export type Side = "BUY" | "SELL" | "LONG" | "SHORT" | "CALL" | "PUT";

export interface Market {
  statistics?: {
    status: "waiting" | "gap" | "delayed" | "ready"; interval: Interval;
    through?: number; count: number; expected: number;
  };
  last_price?: string | null;
  mark_price?: string | null;
  index_price?: string | null;
  index_source?: "binance_okx" | null;
  comparison_price?: string | null;
  comparison_at?: number | null;
  deviation_pct?: number | null;
  age_seconds?: number | null;
  quality?: "ok" | "closed" | "waiting" | "stale" | "unavailable" | "anomaly";
  session?: { calendar: string; open: boolean; next_open: number | null; close: number | null };
  transport?: "primary" | "secondary" | null;
  source?: "binance_spot" | "hyperliquid_xyz" | "gtrade_fx" | "yahoo_reference" | "waiting" | "unavailable";
  reference?: string;
  sample?: number;
  depth_event_at?: number | null;
  depth_received_at?: number | null;
  depth_clock?: "depth" | "depth20" | null;
  symbol: string;
  base: string;
  quote: string;
  name: string;
  name_zh: string;
  category: Category;
  precision: number;
  unit: string;
  quote_per_usdt: string;
  price: string;
  bid: string;
  ask: string;
  high: string | null;
  low: string | null;
  volume: number | null;
  change: string | null;
  change_pct: number | null;
  open: boolean;
  observed_at: number;
}

export type MarginMode = "isolated" | "cross";
export type PositionMode = "hedge" | "one_way";
export type RiskTier = { limit: string; max_leverage: number; maintenance_rate: string };
export type AccountRisk = {
  cross_equity: string; cross_maintenance: string; cross_ratio: string | null; cross_offset?: string;
  portfolio_margin?: string; stress_reserve?: string; stress_pct?: string; stress_deficit?: string;
  isolated_margin: string; maintenance: string; notional: string; spendable: string;
  warning: boolean; stale: boolean; exposure: Record<string, string>;
};

export interface Rules {
  risk_tiers?: RiskTier[];
  rates?: Record<string, string>;
  funding_rate?: string;
  funding_interval?: number;
  tick: number;
  grant: string;
  spot_fee: string;
  futures_fee: string;
  quantity_step: string;
  leverages: number[];
  tickers: string[];
  premiums: Record<string, string>;
}

export interface Candle {
  time: number;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: number | null;
}

export interface Level { price: string; quantity: number; total: number }
type ConsumedDepth = { at: number; sizes: Record<string, string> };
export interface MatchingBook {
  asks?: ConsumedDepth;
  bids?: ConsumedDepth;
  queue?: {
    id: string; side: Exclude<Side, "PUT" | "CALL">; price: string;
    visible: string; ahead: string; external: string;
  }[];
}
export interface Print { price: string; quantity: number; side: "BUY" | "SELL"; time: number; serial?: number }
export interface Detail {
  book_kind?: "simulated" | "public";
  symbol: string;
  timeframe: Interval;
  candles: Candle[];
  book: { asks: Level[]; bids: Level[] };
  trades: Print[];
  liquidation?: Record<"LONG" | "SHORT", Record<string, string | null>>;
}
export interface Snapshot {
  time: number;
  revision?: number;
  source: "local_synthetic" | "public" | "trial_quotes";
  markets: Market[];
  detail?: Detail;
  rules: Rules;
}

export interface Holding {
  symbol: string;
  quantity: string;
  available: string;
  avg_price: string;
  mark: string;
  value: string;
  unrealized_pnl: string;
}
export interface OpenTrade {
  replaceable?: boolean;
  cross_offset?: string;
  margin_mode?: MarginMode;
  position_mode?: PositionMode;
  maintenance_rate?: string;
  funding_rate?: string;
  plan?: TradePlan;
  fresh?: boolean;
  id: string;
  symbol: string;
  product: Product;
  side: Side;
  quantity: string;
  status: "PENDING" | "ACTIVE";
  entry_price: string | null;
  limit_price: string | null;
  mark: string;
  leverage: number | null;
  liquidation_price: string | null;
  strike: string | null;
  expires_at: number | null;
  created_at: number;
  collateral: string;
  fee: string;
  unrealized_pnl: string | null;
}
export type EventKind = "GRANT" | "HOLD" | "CANCEL" | "BUY" | "SELL" | "OPEN" | "CLOSED" | "LIQUIDATED" | "PREMIUM" | "EXPIRED"
  | "COPY_START" | "COPY_PAUSE" | "COPY_RESUME" | "COPY_EXIT" | "COPY_STOP" | "COPY_BUY" | "COPY_SELL" | "COPY_SKIP" | "COPY_OPEN" | "COPY_CLOSE" | "COPY_FUNDING"
  | "COPY_PUBLISH" | "COPY_UNPUBLISH"
  | "DEPOSIT" | "WITHDRAW" | "TRANSFER_IN" | "TRANSFER_OUT" | "CONVERT" | "RESET"
  | "PARTIAL_CLOSE" | "MARGIN" | "FUNDING" | "STOP_LOSS" | "TAKE_PROFIT" | "TRAILING" | "PROTECT";
export type Protection = { take_profit?: string; stop_loss?: string; trail_pct?: string };
export interface SpotExecution {
  time_in_force?: "GTC" | "IOC" | "FOK";
  post_only?: boolean;
  queue?: boolean;
  display_quantity?: string;
  twap_slices?: number;
  twap_interval?: number;
}
export type TradePlan = Protection & SpotExecution & {
  timed_return_bps?: number;
  original_quantity?: string; queue_ahead?: string; visible_quantity?: string;
  released_slices?: number; next_at?: number | null;
  stop_price?: string; triggered_at?: number; extreme?: string; funding?: string; next_funding?: number;
  oco?: boolean; oco_limit?: string; oco_leg?: "limit" | "stop"; exit?: EventKind;
  margin_mode?: MarginMode; position_mode?: PositionMode; maintenance_rate?: string; cross_offset?: string;
};
export interface Execution {
  mode?: "fills";
  signal_price?: string;
  slippage_pct?: string;
  replaces_order_id?: string;
  replaced_by_order_id?: string;
  product?: Product;
  symbol?: string;
  bot?: BotSettings["bot"];
  bot_settings?: BotSettings;
  fixed?: string | null;
  funding_rate?: string;
  origin?: Origin;
  template?: Template;
  alias?: string;
  leader?: string;
  copy_id?: string;
  strategy_release?: string;
  strategy_version?: number;
  portfolio_ids?: string[];
  plan_pnl?: string;
  copy_cash?: string;
  copy_change?: string;
  copy_quantity?: string;
  budget?: string;
  signal_at?: number;
  funding_change?: string;
  funding_balance?: string;
  flow?: string;
  from_asset?: string;
  to_asset?: string;
  sent?: string;
  received?: string;
  previous_value?: string;
  fills?: { price: string; quantity: string }[];
  remaining?: string;
  resting?: boolean;
  funding?: string;
  reason?: string;
  parent_id?: string;
  plan?: TradePlan;
  sample?: number;
}
export interface Entry extends Execution {
  reward?: "referral" | "first_fill" | "three_days";
  administrative?: boolean;
  adjustment_id?: string;
  sequence: number;
  time: number;
  booked_at?: number;
  request_id?: string | null;
  created_at?: number;
  limit_price?: string | null;
  entry_price?: string | null;
  collateral?: string | null;
  strike?: string | null;
  expires_at?: number | null;
  leverage?: number | null;
  amount: string;
  balance: string;
  kind: EventKind;
  id?: string;
  side?: Side;
  quantity?: string;
  price?: string | null;
  realized_pnl?: string | null;
  fee?: string | null;
}
export interface Ledger { entries: Entry[]; before: number | null }
export type Origin = "copy" | "strategy" | "trader" | "bot";
export type BotSettings =
  | { bot: "grid"; lower: string; upper: string; count: number }
  | { bot: "dca"; interval_bars: number };
export type BotRequest = BotSettings & {
  symbol: string; budget: string; fixed: string; stop_pct?: string; take_pct?: string;
};
export type Template = "sma_cross" | "rsi_reversion" | "macd_cross" | "bollinger_breakout" | "dca";
export interface StrategySpec {
  template: Template;
  symbol: string;
  params: Record<string, number>;
  budget: string;
}
export interface PlanDiagnostic {
  at: number; lane: "paper" | "shadow";
  status: "waiting" | "blocked" | "filled" | "partial" | "hold" | "paused" | "stopped" | "started" | "exiting";
  reason: string;
  bar_end?: number; sample?: number; depth_event_at?: number | null; source?: string;
  sequence?: number; version?: number; release?: string; signal?: string;
  side?: "BUY" | "SELL"; quantity?: string; cash_change?: string; fee?: string;
}
export interface CopyPlan {
  next_signal_at?: number;
  channel?: {
    product: "spot" | "futures"; leverage: number; slippage_pct: string; last_signal: number | null;
    closing: boolean; positions: { slot: string; side: "LONG" | "SHORT"; quantity: string; leverage: number;
      margin: string; equity: string; entry_price: string; liquidation_price: string | null; funding: string }[];
  };
  release?: string;
  version?: number;
  diagnostics?: PlanDiagnostic[];
  bot_settings?: BotSettings;
  grid?: { buy: string; sell: string; quantity: string; armed: boolean }[];
  next_at?: number | null;
  origin?: Origin;
  template?: Template;
  params?: Record<string, number>;
  alias?: string;
  publication_id?: string;
  id: string; leader: string; symbol: string; status: "RUNNING" | "PAUSED" | "EXITING" | "SELLING";
  budget: string; cash: string; pnl: string; equity: string; quantity: string; avg_price: string; mark: string;
  stop_pct?: string; take_pct?: string; fixed?: string; fees: string; fills: number; reason?: string;
  started_at: number; last_bar: number; fresh: boolean; realized_pnl: string;
}
export type Movement = "deposit" | "withdraw" | "transfer_in" | "transfer_out";
export type AssetRequest =
  | { operation: Movement; amount: string }
  | { operation: "convert"; amount: string; from_asset: string; to_asset: string; quoted_at: number }
  | { operation: "reset"; expected_sequence: number; confirm: "RESET" };

export type NotificationPreferences = {
  revision: number;
  categories: import("./messageFormat").Message["category"][];
  quiet_start: number | null;
  quiet_end: number | null;
};
export type Arrival = {
  id: number;
  kind: import("./messageFormat").Message["kind"];
  symbol?: string | null;
  origin?: Origin | null;
};

export interface Portfolio {
  grant?: string;
  source?: Snapshot["source"];
  matching?: Record<string, MatchingBook>;
  risk?: AccountRisk;
  inbox?: { generation?: number; unread: number; latest_id: number; alerts: number; kind?: Arrival["kind"] | null; symbol?: string | null;
    origin?: Origin; preferences?: NotificationPreferences; arrival?: Arrival | null };
  copies?: CopyPlan[];
  currencies?: { asset: string; amount: string; value: string }[];
  copy_value?: string;
  funding_account?: string;
  net_flow?: string;
  converted?: string;
  pnl?: string;
  reset_at?: number;
  sequence?: number;
  user: { id: string; email: string; created_at: string; is_admin?: boolean };
  time: number;
  currency: "USDT";
  available: string;
  reserved: string;
  equity: string;
  spot: string;
  futures: string;
  options: string;
  holdings: Holding[];
  active: OpenTrade[];
  history: Ledger;
}

export type TimedOptionOrder = {
  symbol: string; quoted_at: number; product: "options"; side: "CALL" | "PUT";
  duration: number; stake_usdt: string; return_bps: number;
};

export type LegacyOrder = { symbol: string; quantity: string; quoted_at: number } & (
  | (Protection & SpotExecution & { product: "spot"; side: "BUY" | "SELL"; limit_price?: string; stop_price?: string; oco?: boolean })
  | (Protection & { product: "futures"; side: "LONG" | "SHORT"; leverage: number; limit_price?: string; stop_price?: string;
    margin_mode?: MarginMode; position_mode?: PositionMode })
  | { product: "options"; side: "CALL" | "PUT"; duration: number; offset_ticks: number; max_premium?: string }
);
export type Action =
  | ({ action: "bot_start"; quoted_at: number } & BotRequest)
  | ({ action: "asset" } & AssetRequest)
  | ({ action: "strategy_start"; quoted_at: number; mirror: boolean; stop_pct?: string; take_pct?: string } & StrategySpec)
  | { action: "strategy_publish"; id: string; alias: string; share_performance?: boolean }
  | { action: "strategy_unpublish"; id: string }
  | { action: "strategy_portfolio"; operation: "pause" | "resume"; expected_sequence: number;
      plans: { id: string; release: string; last_bar: number }[] }
  | { action: "fill_copy"; id: string; budget: string; fixed: string; stop_pct: string; slippage_pct: string; leverage: number; quoted_at: number }
  | { action: "trader_copy"; id: string; budget: string; fixed: string; stop_pct?: string; take_pct?: string; mirror: boolean; quoted_at: number }
  | { action: "copy_start"; leader: string; budget: string; fixed?: string; stop_pct?: string; take_pct?: string; mirror: boolean; quoted_at: number }
  | { action: "copy_control"; id: string; operation: "pause" | "resume" | "stop" }
  | { action: "place"; order: LegacyOrder | TimedOptionOrder }
  | { action: "cancel"; id: string }
  | { action: "replace"; id: string; quoted_at: number; expected_quantity: string; expected_limit_price: string;
      quantity: string; limit_price: string }
  | { action: "close"; id: string; quoted_at: number; quantity?: string }
  | { action: "margin"; id: string; quoted_at: number; amount: string }
  | (Protection & { action: "protect"; id: string; quoted_at: number });
export type Result = { replayed: boolean; id: string; sequence?: number; event: EventKind; execution?: Execution };
