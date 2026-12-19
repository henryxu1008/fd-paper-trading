import { api } from "./client";

export const MARKET_SYMBOLS = ["BTC-USDT", "XAU-USD"] as const;
export type MarketSymbol = (typeof MARKET_SYMBOLS)[number];
export const MARKET_TIMEFRAMES = ["1m", "5m", "15m", "1h", "1d"] as const;
export type MarketTimeframe = (typeof MARKET_TIMEFRAMES)[number];

export interface LocalMarketQuote {
  symbol: MarketSymbol;
  name: string;
  base_currency: string;
  quote_currency: string;
  mark_price: string | null;
  change_24h_pct: string | null;
  observed_at: number | null;
  source: "local_synthetic";
  market_state: "open" | "market_closed";
  quote_state: "fresh" | "stale" | "unavailable";
  can_trade: boolean;
  timeframes: MarketTimeframe[];
}
export interface LocalMarketBar {
  ts: number;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
}

const base = (accountId: string) => "/accounts/" + encodeURIComponent(accountId) + "/paper-markets";

export const readLocalMarkets = (accountId: string, signal?: AbortSignal) =>
  api.get<{ items: LocalMarketQuote[] }>(base(accountId), { signal, timeout: 12000 }).then(res => res.data.items);
export const readLocalBars = (accountId: string, symbol: MarketSymbol, timeframe: MarketTimeframe, signal?: AbortSignal) =>
  api.get<{ symbol: MarketSymbol; timeframe: MarketTimeframe; source: "local_synthetic"; bars: LocalMarketBar[] }>(
    base(accountId) + "/" + symbol + "/bars", { signal, params: { timeframe, limit: 120 }, timeout: 12000 },
  ).then(res => {
    if (res.data.symbol !== symbol || res.data.timeframe !== timeframe || res.data.source !== "local_synthetic") {
      throw new Error("Unexpected market data for selected chart");
    }
    return res.data.bars;
  });

export const marketSymbol = (value: unknown): value is MarketSymbol =>
  value === "BTC-USDT" || value === "XAU-USD";
