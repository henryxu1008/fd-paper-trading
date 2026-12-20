import type { Account } from "../src/exchange/venueModel";

export function liveFixture(): Account {
  return {
    id: "qa-only", review_id: "b".repeat(64), venue: "okx", can_write: true, writable: true, armed: true, halted: false, rehearsed: true,
    max_order: "100", max_daily: "200", max_leverage: 2, allow_swap: false, allow_auto: false,
    synced_at: Math.floor(Date.now() / 1000), complete: true, matched: true, total_usdt: "300",
    balances: [{ asset: "USDT", free: "300", locked: "0", total: "300", price: "1" }],
    instruments: [{ product: "spot", symbol: "ETHUSDT", contract_size: "1", leverage: "1", position_mode: "net",
      margin_mode: "cash", mark_price: "3000", tick: "0.01", step: "0.001", minimum: "0.001" }],
    unpriced: [], positions: [], changes: [], orders: [], plans: [], events: [], audit: [],
  };
}
