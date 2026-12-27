import Decimal from "decimal.js";
import { amount } from "./format";
import type { Translate } from "./language";
import type { Product, Side } from "./types";

export const accountingPath = "/exchange/accounting";

interface TradeRow {
  id: string; symbol: string; side: Side; product: Product; quantity: string; collateral: string;
}
export interface Book {
  available: string; funding: string; net_flow: string; reserved: string;
  margin: string; premium: string; copy_cash: string;
  holdings: { symbol: string; quantity: string; locked: string; cost_basis: string }[];
  currencies: { asset: string; amount: string }[];
  orders: TradeRow[];
  positions: TradeRow[];
  plans: { id: string; symbol: string; cash: string; quantity: string; cost_basis: string }[];
}
export interface Closing {
  day: string; closed: boolean; opening: string; change: string; closing: string; fees: string; flow: string;
  entries: number; first_sequence: number; last_sequence: number; snapshot: Book;
}
export interface Check {
  code: string; key: string | null; expected: string; actual: string; sequence: number | null; ok: boolean;
}
export interface Report {
  unverified_pnl?: number | null;
  checked_at: number; sequence: number; source: string; ok: boolean; issue_count: number;
  checks: Check[]; issues: Check[]; days: Closing[]; snapshot: Book;
}

const checks: Record<string, [string, string]> = {
  available: ["交易账户可用", "Available to trade"],
  funding: ["资金账户余额", "Funding balance"],
  net_flow: ["累计净流入", "Net inflow"],
  reserved: ["委托冻结", "Order reserves"],
  spot_quantity: ["现货持仓数量", "Spot holding"],
  spot_locked: ["现货冻结数量", "Locked spot quantity"],
  currency: ["币种余额", "Asset balance"],
  margin: ["持仓保证金", "Position margin"],
  premium: ["期权权利金", "Option premiums"],
  position: ["持仓数量", "Position size"],
  entry_price: ["开仓价", "Entry price"],
  order_quantity: ["委托剩余数量", "Remaining order size"],
  cost_basis: ["现货持仓成本", "Spot cost basis"],
  copy_basis: ["计划持仓成本", "Plan cost basis"],
  fee: ["手续费", "Fee"],
  fill_price: ["成交均价", "Average fill price"],
  realized_pnl: ["单笔已实现盈亏", "Realized P&L per fill"],
  trade_pnl: ["订单累计盈亏", "Order P&L"],
  funding_allocated: ["资金费分摊", "Funding allocation"],
  cross_debt: ["全仓垫付", "Cross margin offsets"],
  statement: ["日结一致性", "Statement integrity"],
  copy_cash: ["计划现金", "Plan cash"],
  copy_quantity: ["计划持仓", "Plan positions"],
  sequence: ["流水连续性", "Ledger sequence"],
  balance: ["交易账户余额", "Trading balance"],
  funding_balance: ["资金账户余额", "Funding balance"],
  entry: ["原始流水", "Ledger entry"],
};

export function checkLabel(code: string, t: Translate) {
  return Object.hasOwn(checks, code) ? t(...checks[code]) : code;
}

const numeric = /^-?\d+(\.\d+)?$/;
const LedgerDecimal = Decimal.clone({ precision: 40 });

// Preserve the last differing digit even beyond the wallet's display precision.
export function exact(value: string) {
  if (!numeric.test(value)) return value;
  const formatted = amount(value);
  const plain = formatted.replace(/,/g, "");
  return numeric.test(plain) && new Decimal(value).eq(plain) ? formatted : value;
}

export function difference(row: Check) {
  if (!numeric.test(row.actual) || !numeric.test(row.expected)) return "—";
  const delta = new LedgerDecimal(row.actual).minus(row.expected);
  return (delta.gt(0) ? "+" : "") + exact(delta.toFixed());
}

export function dailyCsv(days: Closing[]) {
  const columns = "day_utc,closed,opening_usdt,change_usdt,closing_usdt,fees_usdt,net_inflow_usdt,entries,first_sequence,last_sequence";
  return [columns, ...days.map(d => [
    /^\d{4}-\d{2}-\d{2}$/.test(d.day) ? d.day : "", d.closed ? 1 : 0,
    ...[d.opening, d.change, d.closing, d.fees, d.flow, d.entries, d.first_sequence, d.last_sequence]
      .map(v => numeric.test(String(v)) ? v : ""),
  ].join(","))].join("\r\n");
}
