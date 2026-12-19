import type { Market, Portfolio, Rules, Snapshot } from "./types";
export const btc: Market = {
  symbol: "BTCUSDT", base: "BTC", quote: "USDT", name: "Bitcoin", name_zh: "比特币",
  category: "crypto", precision: 2, unit: "", quote_per_usdt: "1",
  price: "50000", bid: "49998.75", ask: "50001.25", high: "50750", low: "47980", volume: 1000,
  change: "20.50", change_pct: 0.041, open: true, observed_at: 1800000000,
};
export const rules: Rules = {
  tick: 2, grant: "10000", spot_fee: "0.001", futures_fee: "0.0004", quantity_step: "0.000001",
  leverages: [1, 2, 5, 10, 100], tickers: ["BTCUSDT"], premiums: { 60: "0.0005", 300: "0.001" },
};
export const quotes: Snapshot = {
  time: btc.observed_at, source: "local_synthetic", rules, markets: [btc],
  detail: { symbol: btc.symbol, timeframe: "1m", candles: [], trades: [],
    book: { asks: [{ price: btc.ask, quantity: 1, total: 1 }], bids: [{ price: btc.bid, quantity: 1, total: 1 }] } },
};
export const wallet: Portfolio = {
  user: { id: "tester-1", email: "tester@example.invalid", created_at: "2026-12-19" },
  time: btc.observed_at, currency: "USDT", available: "9200", reserved: "0", equity: "9700",
  spot: "500", futures: "0", options: "0", active: [], history: { entries: [], before: null },
  holdings: [{ symbol: btc.symbol, quantity: "0.01", available: "0.01", avg_price: "49000",
    mark: btc.price, value: "500", unrealized_pnl: "10" }],
};
