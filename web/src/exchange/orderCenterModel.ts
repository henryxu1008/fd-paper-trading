import { endpoint as demoPath, type Order, type Venue } from "./connectionOrders";
import { endpoint as livePath, labels, type Instruction, type NativeLinks } from "./venueModel";
import { statusLabel } from "./TradeReport";
import { connectionText } from "./locales/connections";
import { orderText } from "./locales/orderCenter";
import type { EventKind, Product, Side } from "./types";
import type { Translate } from "./language";

export const path = "/exchange/order-center";
export const environments = ["paper", "demo", "live"] as const;
export const sources = ["manual", "copy", "strategy", "trader", "bot", "plan", "rehearsal", "imported"] as const;
export const views = ["all", "open", "closed", "attention"] as const;
export type Filters = Partial<Record<"environment" | "source" | "venue" | "account" | "view" | "q" | "symbol", string>>;
type Environment = typeof environments[number];
type Status = keyof typeof statusLabel | Order["status"];
type Reason = "unbound" | "unverified" | "order_mismatch" | "fill_mismatch" | "liquidated" |
  "submitting" | "unknown" | "cancel_pending" | "rejected";
export interface CenterOrder extends NativeLinks {
  native?: Instruction | null;
  origin: Environment | "imported"; environment: Environment; reference: string;
  venue: Venue | null; site: string | null; account: string | null; current_account: string | null;
  product: Product | "swap"; symbol: string; quote: string; side: Side | null; source: typeof sources[number];
  status: Status; active: boolean; quantity: string | null; filled: string | null; price: string | null;
  client_id: string | null; venue_order_id: string | null; busy: boolean; updated_at: number;
  attention: Reason | null; recoverable: boolean;
}
export interface Page {
  items: CenterOrder[]; owner_id: string; accounts: string[]; before: string | null;
}
type Benchmark = "arrival" | "paper_fill" | "signal_close";
type Mean = { value: string | null; samples: number };
export interface QualityReport {
  owner_id: string; as_of: number; limit: number; truncated: boolean;
  groups: {
    origin: CenterOrder["origin"]; orders: number;
    fill_pct: Mean; ack_seconds: Mean; first_fill_seconds: Mean; cancel_seconds: Mean; cancel_pct: Mean;
    cancel_attempts: number; cancel_pending: number; cancel_lost: number;
    slippage: { benchmark: Benchmark; bps: Mean }[];
  }[];
}
export interface OrderQuality {
  benchmark: Benchmark | null; benchmark_price: string | null; average_price: string | null;
  slippage_bps: string | null; fill_pct: string | null;
  signal_seconds: number | null; ack_seconds: number | null; first_fill_seconds: number | null;
  cancel_seconds: number | null; cancel_outcome: "canceled" | "lost" | "pending" | null;
}
type Receipt = {
  at: number; event_id?: string; status?: Status; filled?: string | null; kind?: EventKind;
  operation: "ledger" | "fill" | "sync" | "gap" | "place_intent" | "cancel_intent" | "fetch" | "place" | "cancel" |
    "amend" | "amend_intent" | "not_sent" | "unverified";
  quantity?: string | null; price?: string | null; fee?: string | null; fee_asset?: string | null;
  levels?: { price: string; quantity: string }[];
};
type Terms = { price: string; quantity: string };
export interface OrderDiagnostic {
  steps: {
    stage: "market" | "signal" | "risk" | "reservation" | "submission" | "receipt" | "fills" | "ledger" | "reconciliation";
    state: "recorded" | "waiting" | "blocked" | "missing" | "conflict";
    at: number | null; reference: string | null;
  }[];
  reason: string | null;
  risks?: string[];
  next: "none" | "monitor" | "verify_order" | "reconcile" | "review_risk" | "rebind" | "review_liquidation";
  source_order: string | null;
  plan_id: string | null;
}
export interface Detail {
  quality?: OrderQuality;
  diagnostics?: OrderDiagnostic;
  amendments?: { request_id: string; at: number; previous: Terms; proposed: Terms;
    status: "confirmed" | "superseded" | "not_sent" | "pending"; resolved_at: number | null }[];
  owner_id: string; order: CenterOrder; events: Receipt[]; attributed: string | null;
  opening_unitemized?: string | null;
  fees: { asset: string; amount: string }[];
}

export const orderLists = (owner: string) => ["exchange", "portfolio", "order-center", owner] as const;
export const orderDetails = (owner: string) => ["exchange", "portfolio", "order-detail", owner] as const;
const listFields = ["status", "active", "busy", "attention", "filled", "quantity", "price", "updated_at",
  "current_account", "recoverable", "venue_order_id"] as const;
export const sameSummary = (a: CenterOrder, b: CenterOrder) => listFields.every(k => a[k] === b[k]);

export const rowKey = (row: CenterOrder) => row.origin + "/" + row.reference;
export const status = (value: Status, t: Translate) => Object.hasOwn(statusLabel, value)
  ? t(...statusLabel[value as keyof typeof statusLabel]) : connectionText(t)(value as Order["status"]);
export const explanation = (value: Reason, t: Translate) => {
  switch (value) {
    case "submitting": case "unknown": return orderText(t)("unverified");
    case "cancel_pending": return connectionText(t)("cancelHint");
    case "rejected": return connectionText(t)("rejected");
    default: return orderText(t)(value);
  }
};

export function accountName(row: CenterOrder, t: Translate) {
  if (row.environment === "paper") return orderText(t)("paper");
  return [row.venue ? labels[row.venue] : orderText(t)("orphan"), row.site?.toUpperCase(), row.account]
    .filter(Boolean).join(" · ");
}

export function originalPage(row: CenterOrder) {
  if (row.origin === "paper") return "/orders?" + new URLSearchParams({ symbol: row.symbol, order_id: row.reference });
  if (row.origin === "demo") return row.venue && "/connections?venue=" + row.venue;
  return row.current_account && "/venues?tab=orders&account=" + encodeURIComponent(row.current_account);
}

// Recovery is a lookup on a previously recorded order. There is no generic
// order API, user-selected target or fallback to another execution environment.
export function lookup(row: CenterOrder) {
  if (!row.recoverable || !row.active || !/^[0-9a-f-]{36}$/.test(row.reference)) return null;
  const suffix = "/orders/" + row.reference + "/refresh";
  if (row.origin === "demo" && row.environment === "demo" && row.venue && Object.hasOwn(labels, row.venue))
    return demoPath + "/" + row.venue + suffix;
  if (row.origin === "live" && row.environment === "live" && row.current_account && /^[a-z][a-z0-9_-]{0,31}$/.test(row.current_account))
    return livePath + "/" + row.current_account + suffix;
  return null;
}
