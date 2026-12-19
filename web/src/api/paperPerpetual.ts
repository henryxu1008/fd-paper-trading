import { api } from "./client";

export type Side = "LONG" | "SHORT";
export type Scenario = "UP" | "DOWN" | "RESET";
export interface PerpetualReceipt {
  id: string;
  position_id: string;
  kind: "OPEN" | "CLOSE" | "LIQUIDATION";
  side: Side;
  quantity: string;
  price: string;
  fee: string;
  realized_pnl: string;
  occurred_at: string;
}
export interface PerpetualSnapshot {
  market: {
    symbol: string;
    mark_price: string;
    scenario: Scenario;
    quantity_step: string;
    leverage_options: number[];
    fee_rate: string;
    quote_state: "fresh" | "stale" | "unavailable";
    observed_at: number | null;
    market_state: "open";
    source: "local_synthetic";
  };
  wallet: { currency: string; available: string; reserved: string; equity: string };
  position: null | {
    id: string;
    side: Side;
    quantity: string;
    leverage: number;
    entry_price: string;
    isolated_margin: string;
    liquidation_price: string | null;
    unrealized_pnl: string;
    opened_at: string;
  };
  receipts: PerpetualReceipt[];
  journal: { id: string; kind: string; amount: string; balance_after: string; occurred_at: string }[];
}

export type Action =
  | { kind: "open"; side: Side; quantity: string; leverage: number }
  | { kind: "close"; position_id: string }
  | { kind: "scenario"; scenario: Scenario };

export type PendingAction = Action & { client_request_id: string };
const base = (accountId: string) => "/accounts/" + encodeURIComponent(accountId) + "/paper-perpetual";
export const readPerpetual = (accountId: string, signal?: AbortSignal) =>
  api.get<PerpetualSnapshot>(base(accountId), { signal, timeout: 12000 }).then(res => res.data);
export const sendPerpetual = (accountId: string, { kind, ...body }: PendingAction) =>
  api.post<{ replayed: boolean; receipt: PerpetualReceipt | null; snapshot: PerpetualSnapshot }>(
    base(accountId) + "/" + kind, body, { timeout: 12000 },
  ).then(res => res.data);

export function isPendingAction(value: unknown): value is PendingAction {
  if (!value || typeof value !== "object") return false;
  const a = value as Partial<PendingAction>;
  if (typeof a.client_request_id !== "string" || !/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(a.client_request_id)) return false;
  switch (a.kind) {
    case "open": return (a.side === "LONG" || a.side === "SHORT") && typeof a.quantity === "string" && isQuantity(a.quantity)
      && typeof a.leverage === "number" && Number.isSafeInteger(a.leverage) && a.leverage > 0;
    case "close": return typeof a.position_id === "string" && a.position_id.length > 0;
    case "scenario": return a.scenario === "UP" || a.scenario === "DOWN" || a.scenario === "RESET";
    default: return false;
  }
}

export function isQuantity(value: string): boolean {
  // The server owns sizing and step validation; this only rejects malformed or zero input.
  return /^(?:0|[1-9]\d?)(?:\.\d{1,6})?$/.test(value) && /[1-9]/.test(value);
}

const rejectionMessages: Record<string, string> = {
  invalid_order: "参数无效，请检查数量与杠杆。",
  insufficient_usdt: "模拟 USDT 可用余额不足。",
  position_exists: "该账户已有模拟永续仓位，请先平仓。",
  position_not_active: "仓位已不在持仓中，请查看最近记录。",
  position_in_other_account: "同一用户已有其他账户的模拟永续仓位，请切换到对应账户操作。",
  not_found: "当前账户已不可用，请切换模拟账户。",
  validation_error: "参数未通过校验，请检查后重试。",
  quote_stale: "模拟报价已过期，请先选择情景更新标记价。",
  quote_unavailable: "目前没有可用模拟报价，请先选择情景更新标记价。",
};

export function actionRejection(error: unknown): string | null {
  const { status, data } = (error as { response?: { status?: number; data?: { error?: { code?: string } } } })?.response ?? {};
  const code = data?.error?.code;
  if (!status || ![400, 404, 409, 422].includes(status) || !code || !Object.prototype.hasOwnProperty.call(rejectionMessages, code)) return null;
  return rejectionMessages[code];
}
