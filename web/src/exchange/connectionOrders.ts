import Decimal from "decimal.js";
import { isAxiosError } from "axios";
import { localError, type Translate } from "./language";
import { connectionText, isConnectionError } from "./locales/connections";

export const endpoint = "/exchange/connections";
export const venues = { binance: "Binance Spot Testnet", okx: "OKX Demo" };
export type Venue = keyof typeof venues;
export interface Connection { venue: Venue; configured: boolean; enabled: boolean }
export const pairs = { BTCUSDT: "BTC", ETHUSDT: "ETH" };
export interface Ticket {
  request_id: string; venue: Venue; symbol: keyof typeof pairs; side: "BUY" | "SELL";
  quantity: string; price: string;
}
export interface Order extends Ticket {
  client_id: string; venue_order_id: string | null; filled: string | null;
  status: "submitting" | "open" | "partial" | "filled" | "canceled" | "rejected" | "cancel_pending" | "unknown";
  created_at: number; updated_at: number;
}
export const demoSites = { global: "Global · openapi.okx.com", us: "US / AU · us.okx.com", eea: "EEA · eea.okx.com" };
export type DemoSite = keyof typeof demoSites;
export const registrationHosts: Record<DemoSite, string> = {
  global: "www.okx.com", us: "app.okx.com", eea: "my.okx.com",
};
export type DemoReceipt = {
  site?: DemoSite;
  request_id: string; started_at: number; observed_at: number | null; cancel_at: number | null;
  finished_at: number | null; expires_at: number | null; result: "pending" | "passed" | "failed" | "expired";
  status: Order["status"]; filled: string | null; price: string; quantity: string;
};
export interface Snapshot {
  owner_id: string; connections: Connection[]; orders: Order[];
  okx_site?: DemoSite | null; okx_rehearsal?: DemoReceipt | null;
}
export const awaiting = (order: Pick<Order, "status">) => ["submitting", "cancel_pending", "unknown"].includes(order.status);
export const resting = (order: Pick<Order, "status">) => order.status === "open" || order.status === "partial";

// Keep the actual decimal strings through review and submission. A product
// of two 18-digit inputs and a contract size can exceed decimal.js's default precision.
const Exact = Decimal.clone({ precision: 110 });
const valid = (s: string) => /^(?:0|[1-9]\d{0,9})(?:\.\d{1,8})?$/.test(s) && new Exact(s).gt(0);
export function orderValue(price: string, quantity: string, contractSize = "1") {
  return valid(price) && valid(quantity) && /^\d{1,24}(?:\.\d{1,24})?$/.test(contractSize) && new Exact(contractSize).gt(0)
    ? new Exact(price).times(quantity).times(contractSize).toFixed() : null;
}

export function connectionError(err: unknown, t: Translate) {
  const code = isAxiosError(err) ? err.response?.data?.error?.code : null;
  return isConnectionError(code) ? connectionText(t)(code) : localError(err, t);
}
