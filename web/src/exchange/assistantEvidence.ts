import type { Market, PlanDiagnostic, Product, Side, Snapshot, StrategySpec, Template } from "./types";

export type Fact = { key: string; value: string; unit: string };
type Fields = { at: number; symbol: string | null; reference: string; reason: string; facts: Fact[] };
export type Evidence = Fields & (
  | { kind: "order"; status: string; product: Product; side: Side | null; benchmark?: "arrival" | "signal_close" | null }
  | { kind: "strategy"; status: string; template: Template; params: Record<string, number>; version: number;
      release?: string | null; fill_order?: string | null; decisions?: PlanDiagnostic[] }
  | { kind: "day" }
);
export type Citation = {
  sequence?: number; reference?: string;
  source: "market" | "portfolio" | "review" | "strategies" | "orders" | "plans"; at: number;
  start: number | null; provider: Market["source"] | "local_synthetic" | null;
};
export type Trend = {
  start: number; end: number; unit: string; closes: string[]; change_pct: string;
  sma5: number; sma20: number; rsi14: number | null; direction: "rising" | "falling" | "flat" | "mixed";
};
export type Exposure = {
  gross: string; sequence: number; at: number;
  rows: { symbol: string; mark: string; unit: string; gross: string; share: string; down: string; up: string }[];
};
export type Attribution = {
  start: number; at: number;
  rows: { symbol: string; fills: number; closed: number; fees: string | null; realized_pnl: string | null }[];
};
export type Research = { trend?: Trend | null; exposure?: Exposure | null; attribution?: Attribution | null };
export type Answer = {
  owner_id: string;
  intent: "diagnosis" | "compare" | "behavior" | "market" | "portfolio" | "review" | "strategy" | "orders" | "explain" | "anomalies" | "report" | "unknown";
  at: number; symbol: string | null; engine: "local" | "ollama" | "fallback";
  source: Snapshot["source"]; facts: Fact[]; findings: string[];
  draft: StrategySpec | null; research?: Research; citations: Citation[]; records?: Evidence[];
};
export type Focus = { kind: "order" | "strategy"; reference: string } | { kind: "pair"; ids: [string, string] };

export function selection(target?: Focus) {
  if (!target) return {};
  if (target.kind === "pair") return { compare_ids: target.ids };
  return target.kind === "order" ? { order_id: target.reference } : { plan_id: target.reference };
}
export type Turn = { question: string; symbol: string; answer: Answer; focus?: Focus };

// Links carry only a record selector. Never carry a question, trading instructions
// or cached evidence from the source page. The server rechecks record ownership.
export function selectedRecord(state: unknown, owner: string): Focus | undefined {
  if (!state || typeof state !== "object" || !("analysis" in state)) return;
  const entry = state.analysis;
  if (!entry || typeof entry !== "object" || !("owner" in entry) || entry.owner !== owner ||
      !("kind" in entry) || !("reference" in entry)) return;
  const { kind, reference } = entry;
  if ((kind !== "strategy" && kind !== "order") || typeof reference !== "string") return;
  if (/^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i.test(reference) ||
      (kind === "order" && /^copy-[1-9]\d{0,18}$/.test(reference))) return { kind, reference };
}

export function reviewPath(symbol: string | null, start: number | null, at: number) {
  const date = (s: number) => new Date(s * 1000).toISOString().slice(0, 10);
  const params = new URLSearchParams({ start: date(start ?? at), end: date(at) });
  if (symbol) params.set("symbol", symbol);
  return "/review?" + params;
}

export function ordersPath(symbol: string | null, reference?: string) {
  const params = new URLSearchParams({ environment: "paper" });
  if (reference) params.set("q", reference);
  else if (symbol) params.set("symbol", symbol);
  return "/order-center?" + params;
}

export const versionsPath = (id?: string) =>
  "/strategies?tab=versions" + (id ? "&plan=" + encodeURIComponent(id) : "");
