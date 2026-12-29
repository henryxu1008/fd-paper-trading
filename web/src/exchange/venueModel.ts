import { isAxiosError } from "axios";
import { localError, type Translate } from "./language";
import { liveText, isVenueError } from "./locales/venues";
import { executionReason } from "./executionReason";
import type { Adapter, Credential, Order, StreamStatus, Ticket, Venue } from "./connectionOrders";

export const endpoint = "/exchange/venues";
export const labels = { binance: "Binance", okx: "OKX" };
export type Product = "spot" | "swap";
type Terms = {
  symbol: Ticket["symbol"]; product: Product; leverage: string; margin_mode: "cash" | "isolated" | "cross";
  position_mode: "net" | "hedge";
};
export type Instruction = { kind: "take_profit" | "stop_loss"; trigger: string }
  | { kind: "trigger"; trigger: string; direction: "above" | "below" }
  | { kind: "oco"; trigger: string; stop_trigger: string; stop_price: string };
export type NativeFeature = Instruction["kind"] | "amend_quantity" | "amend_price";
export type NativeLinks = {
  group_id?: string; member?: "take_profit" | "stop_loss"; peer?: string; amended?: boolean;
  pending?: { request_id: string; quantity: string; price: string };
};
export type Instrument = Terms & {
  native?: NativeFeature[];
  tick: string; step: string; minimum: string; contract_size: string; mark_price: string | null; min_notional?: string | null;
};
export type Request = Terms & Omit<Ticket, "venue"> & { reduce_only: boolean; native?: Instruction };
export type LiveOrder = Request & Pick<Order, "client_id" | "venue_order_id" | "filled" | "status" | "created_at">
  & NativeLinks & { plan_id: string | null; revision?: number; reserved_notional?: string };
export type Source = { id: string; kind: "copy" | "strategy" | "bot"; symbol: string; name: string;
  source_release?: string | null; version?: number | null };
export type Plan = Omit<Source, "name"> & {
  blocked?: { at: number; reason: string; risks: string[] } | null;
  source_id: string; budget: string; used: string; status: "active" | "paused" | "exited";
};
type Entry = {
  id: string; kind: "order" | "fill" | "funding" | "liquidation"; symbol: string; product: Product;
  side: string | null; quantity: string | null; price: string | null; fee: string | null;
  fee_asset: string | null; status: string | null; at: number;
};
export type DetachedReview = {
  recovery_id: string; started_at: number; synced_at: number | null; snapshot_revision: number;
  alias: string | null; venue: Venue | null; site: string | null;
  pending: number; missing_orders: number; can_archive: boolean;
};
export type RestoreReview = {
  recovery_id: string; started_at: number; snapshot_revision: number; pending: number;
  restored_orders_verified?: boolean; unidentified_orders?: number; reviewed_gaps?: number; gap_requests?: string[];
  orders_verified: boolean; funds_verified: boolean; can_confirm: boolean; missing_orders?: number;
};
type SiteCheck = { id: string; status: "passed" | "failed" | "missing" | "expired" | "invalid";
  measures?: Record<string, number | null>; disposition?: string; measured_at?: number; started_at?: number | null };
export type Acceptance = {
  scope: "matched" | "missing" | "mismatch"; complete: boolean;
  checks: SiteCheck[]; emulator?: SiteCheck;
  decision?: "pending" | "approved" | "hold"; reviewed_at?: number | null;
  blockers?: string[];
  rollout?: {
    state: "blocked" | "pending" | "invalid" | "hold" | "rollback" | "complete";
    next_percent: number | null;
    stages: Array<{
      percent: number; at: number; blockers: string[];
      concurrency: number; required_concurrency: number; measured_rps: number; required_rps: number;
      p95_ms: number | null; limit_ms: number;
    }>;
  };
  incidents?: { check: string; at: number; disposition: string; resolved_at?: number | null }[];
};
export interface Account {
  recovery?: RestoreReview;
  catching_up?: boolean;
  credential?: Credential;
  adapter?: Adapter; stream?: StreamStatus | null;
  review_id: string;
  checks?: Overview["checks"];
  keys_checked_at?: number | null;
  id: string; venue: Venue; can_write: boolean; max_order: string; max_daily: string; max_leverage: number;
  allow_swap: boolean; allow_auto: boolean; synced_at: number | null; complete: boolean; matched: boolean;
  total_usdt: string; unpriced: string[]; changes: string[]; armed: boolean; halted: boolean; writable: boolean;
  instruments: Instrument[]; events: Entry[]; orders: LiveOrder[]; plans: Plan[];
  rehearsed: boolean; audit: {at: number; action: string}[];
  balances: {asset: string; free: string; locked: string; total: string; price: string | null}[];
  positions: {
    symbol: string; side: "LONG" | "SHORT"; quantity: string; mark_price: string | null; notional: string | null;
    leverage: string | null; margin_mode: "isolated" | "cross"; liquidation_price: string | null; margin_ratio: string | null;
  }[];
}
export type Check = "operator" | "public_quotes" | "credentials" | "limits" | "verified_keys" | "rehearsal" |
  "reconciliation" | "device" | "backup" | "orders_checked";
export type RiskCaps = {
  max_gross: string; max_pending: string; max_orders: number; max_daily: string; max_auto: string; max_drawdown_pct: string;
};
export type PortfolioRisk = {
  effective_limits?: Pick<RiskCaps, "max_daily" | "max_auto" | "max_pending">;
  equity_ready?: boolean;
  limits: RiskCaps | null; reasons: string[]; circuit: string | null; review_id: string; since: number | null;
  failures: number; accounts: number; equity: string; peak: string; drawdown_pct: string; daily: string;
  spot: string; swaps: string; pending: string; orders: number; gross: string; capacity: string;
  auto: string; allocated: string; manual_room: string; symbols: Record<string, string>;
};
export interface Overview {
  detached?: DetachedReview[];
  risk?: PortfolioRisk;
  acceptance?: Acceptance;
  managed?: boolean;
  owner_id: string; accounts: Account[]; total_usdt: string; sources: Source[]; public_quotes: boolean;
  checks: { id: Check; passed: boolean }[];
}

export type Action = { kind: "arm" | "halt" | "check_keys" | "disarm" }
  | { kind: "submit"; order: Request; contractSize: string; value: string }
  | { kind: "recovery"; review: RestoreReview }
  | { kind: "gapReview"; review: RestoreReview; request_id: string }
  | { kind: "cancel"; order: LiveOrder }
  | { kind: "amend"; order: LiveOrder; request_id: string; revision: number; price: string; quantity: string }
  | { kind: "authorize"; request_id: string; source: Source; budget: string }
  | { kind: "pause" | "resume" | "exit"; plan: Plan };
export type Confirm = (action: Action) => void;
export const accountName = (a: Account) =>
  [labels[a.venue], a.adapter?.rest_host, a.id].filter(Boolean).join(" · ");
export const active = (a: Account) => a.writable && a.armed && !a.halted;
export const instrumentId = (i: Instrument) => [i.product, i.symbol, i.margin_mode].join("-");
export const tradingInstruments = (a: Account) => a.instruments.filter(i =>
  i.position_mode === "net" && (i.product === "spot" || (a.venue === "okx" && a.allow_swap)));
export function reducibleQuantity(a: Account, { symbol, margin_mode, side }: Pick<Request, "symbol" | "margin_mode" | "side">) {
  const opposite = side === "BUY" ? "SHORT" : "LONG";
  return a.positions.find(p => p.symbol === symbol && p.margin_mode === margin_mode && p.side === opposite)?.quantity ?? "0";
}
export const challenge = (action: Action) => ["arm", "submit", "amend", "authorize", "resume"].includes(action.kind);
export function command(action: Action) {
  switch (action.kind) {
    case "check_keys": return { path: "check-keys" };
    case "gapReview": return { path: "recovery/gap", data: {
      recovery_id: action.review.recovery_id, snapshot_revision: action.review.snapshot_revision, reviewed: true,
      request_id: action.request_id,
    } };
    case "recovery": return { path: "recovery", data: {
      recovery_id: action.review.recovery_id, snapshot_revision: action.review.snapshot_revision, reviewed: true,
    } };
    case "arm": case "halt": case "disarm": return { path: action.kind };
    case "submit": return { path: "orders", data: action.order };
    case "amend": return { path: "orders/" + encodeURIComponent(action.order.request_id) + "/amend", data: {
      request_id: action.request_id, revision: action.revision, price: action.price, quantity: action.quantity,
    } };
    case "cancel": return { path: "orders/" + encodeURIComponent(action.order.request_id) + "/cancel" };
    case "authorize": return { path: "plans", data: {
      request_id: action.request_id, source_id: action.source.id, budget: action.budget,
      ...(action.source.source_release && { source_release: action.source.source_release }),
    } };
    case "pause": case "resume": case "exit": return {
      path: "plans/" + encodeURIComponent(action.plan.id) + "/" + action.kind,
      ...(action.kind === "resume" && action.plan.source_release && {
        data: { source_release: action.plan.source_release },
      }),
    };
  }
}

export function venueError(err: unknown, t: Translate) {
  const response = isAxiosError(err) ? err.response : undefined;
  const code = response?.data?.error?.code;
  if (code === "venue_risk" || code === "venue_limit") {
    const fields = response?.data?.error?.fields;
    const risks = Array.isArray(fields) ? fields.flatMap(item =>
      item?.field === "risk" && typeof item.code === "string" ? [item.code] : []) : [];
    return executionReason(code === "venue_risk" ? "risk" : "limit", risks, t);
  }
  if (isVenueError(code)) return liveText(t)(code);
  return response && response.status < 500 ? localError(err, t) : liveText(t)("statusUnknown");
}
