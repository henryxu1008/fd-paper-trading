export const categories = ["stock", "forex", "crypto", "commodities"] as const;
export const intervals = ["1m", "5m", "15m", "1h", "4h", "1d"] as const;
export type Category = typeof categories[number];
export type Interval = typeof intervals[number];
export type Product = "spot" | "futures" | "options";
export type Side = "BUY" | "SELL" | "LONG" | "SHORT" | "CALL" | "PUT";

export interface Market {
  source?: "binance_spot" | "yahoo_reference" | "waiting" | "unavailable";
  reference?: string;
  sample?: number;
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
  high: string;
  low: string;
  volume: number;
  change: string;
  change_pct: number;
  open: boolean;
  observed_at: number;
}

export interface Rules {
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
  volume: number;
}

export interface Level { price: string; quantity: number; total: number }
export interface Print { price: string; quantity: number; side: "BUY" | "SELL"; time: number; serial?: number }
export interface Detail {
  symbol: string;
  timeframe: Interval;
  candles: Candle[];
  book: { asks: Level[]; bids: Level[] };
  trades: Print[];
  liquidation?: Record<"LONG" | "SHORT", Record<string, string | null>>;
}
export interface Snapshot {
  time: number;
  source: "local_synthetic" | "public";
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
  | "PARTIAL_CLOSE" | "MARGIN" | "FUNDING" | "STOP_LOSS" | "TAKE_PROFIT" | "TRAILING" | "PROTECT";
export type Protection = { take_profit?: string; stop_loss?: string; trail_pct?: string };
export type TradePlan = Protection & {
  stop_price?: string; triggered_at?: number; extreme?: string; funding?: string; next_funding?: number;
  oco?: boolean; exit?: EventKind;
};
export interface Execution {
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
  sequence: number;
  time: number;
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
  product?: Product;
  symbol?: string;
  side?: Side;
  quantity?: string;
  price?: string | null;
  realized_pnl?: string | null;
  fee?: string | null;
}
export interface Ledger { entries: Entry[]; before: number | null }
export interface Portfolio {
  sequence?: number;
  user: { id: string; email: string; created_at: string };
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

type Order = { symbol: string; quantity: string; quoted_at: number } & (
  | (Protection & { product: "spot"; side: "BUY" | "SELL"; limit_price?: string; stop_price?: string })
  | (Protection & { product: "futures"; side: "LONG" | "SHORT"; leverage: number; limit_price?: string; stop_price?: string })
  | { product: "options"; side: "CALL" | "PUT"; duration: number; offset_ticks: number }
);
export type Action =
  | { action: "place"; order: Order }
  | { action: "cancel"; id: string }
  | { action: "close"; id: string; quoted_at: number; quantity?: string }
  | { action: "margin"; id: string; quoted_at: number; amount: string }
  | (Protection & { action: "protect"; id: string; quoted_at: number });
export type Result = { replayed: boolean; id: string; event: EventKind; execution?: Execution };
