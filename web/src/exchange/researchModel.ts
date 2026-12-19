import Decimal from "decimal.js";
import { utc } from "./format";
import type { Translate } from "./language";
import type { Grid, Inputs } from "./strategyInputs";
import type { StrategySpec, Template } from "./types";

export const barsPerDay = { "15m": 96, "1h": 24, "4h": 6, "1d": 1 };
export const limits = {
  fee_bps: [0, 100], slippage_bps: [0, 500], delay_bars: [1, 10],
  participation_pct: [0.01, 100], train_bars: [1, 10000], test_bars: [1, 10000],
} as const;
export type Cost = keyof typeof limits;
export type Objective = "return_pct" | "sharpe" | "drawdown_pct";
export interface Settings extends Record<Cost, number> {
  template: Template; symbols: string[]; budget: string; grid: Grid;
  start: string; end: string; timeframe: keyof typeof barsPerDay; objective: Objective;
}
export type Draft = Omit<Settings, Cost | "grid"> & Record<Cost, string> & { rolling: boolean; values: Inputs };

type Params = StrategySpec["params"];
interface Performance {
  return_pct: number; drawdown_pct: number; sharpe: number | null; trade_count: number;
}
export interface Stats extends Performance {
  sortino: number | null; calmar: number | null; annualized_pct: number | null;
  win_rate_pct: number | null; profit_factor: number | null; benchmark_pct: number; excess_pct: number;
  initial: number; final: number; fees: number; slippage: number; rejected: number; partial: number;
}
export interface Point {
  ts: number; equity: number; benchmark: number; drawdown_pct: number;
}
interface Result {
  params: Params; quantities: Record<string, number>; stats: Stats; curve: Point[];
  trades: { ts: number; signal_ts: number; symbol: string; side: "BUY" | "SELL"; quantity: number;
    requested: number; price: number; fee: number; slippage: number; realized: number | null }[];
  ranking: (Performance & { params: Params })[];
  windows: { train_start: number; train_end: number; test_start: number; test_end: number;
    params: Params; train_return_pct: number; return_pct: number; drawdown_pct: number }[];
  monthly: { month: string; return_pct: number; benchmark_pct: number; drawdown_pct: number }[];
}
interface Metadata {
  id: string; created_at: number; source: string; settings: Settings; version: number; fingerprint: string;
}
export type Report = Metadata & { result: Result };
export type Summary = Metadata & { stats: Stats };
export function reportLabel(row: Summary) {
  const { symbols, timeframe } = row.settings;
  const markets = symbols[0] + (symbols.length > 1 ? " +" + (symbols.length - 1) : "");
  return "v" + row.version + " · " + utc(row.created_at, true).slice(0, 10) + " · " + markets + " · " + timeframe;
}
export interface Deviation {
  fills: number; matched: number; mean_bps: number | null;
  rows: { symbol: string; side: string; time: number; price: number; expected: number | null; bps: number | null }[];
}

export function dateRange(now: number, days: number) {
  return { start: utc(now - days * 86400, true).slice(0, 10), end: utc(now - 86400, true).slice(0, 10) };
}

function span({ start, end, timeframe }: Pick<Settings, "start" | "end" | "timeframe">) {
  const days = 1 + (Date.parse(end) - Date.parse(start)) / 86400000;
  return { days, bars: days * barsPerDay[timeframe] };
}

// Keep four test windows when switching presets until the user customizes them.
export function suggestedWindows(input: Pick<Settings, "start" | "end" | "timeframe">) {
  const { bars } = span(input);
  if (!(bars > 0 && bars <= 10000)) return {};
  const train = Math.max(45, Math.ceil(bars / 3));
  return { train_bars: String(train), test_bars: String(Math.max(1, Math.ceil((bars - train) / 4))) };
}

export function toDraft(settings: Settings): Draft {
  const { grid, ...rest } = settings;
  return {
    ...rest, rolling: !!settings.train_bars,
    values: Object.fromEntries(Object.entries(grid).map(([key, list]) => [key, list.join(", ")])),
    fee_bps: String(settings.fee_bps), slippage_bps: String(settings.slippage_bps),
    delay_bars: String(settings.delay_bars), participation_pct: String(settings.participation_pct),
    train_bars: String(settings.train_bars || 180), test_bars: String(settings.test_bars || 90),
  };
}

export function readPlan(draft: Draft, grid: Grid, count: number, yesterday: string, t: Translate) {
  const { rolling, values, ...input } = draft;
  const { days, bars } = span(input);
  const settings: Settings = {
    ...input, grid, fee_bps: Number(input.fee_bps), slippage_bps: Number(input.slippage_bps),
    delay_bars: Number(input.delay_bars), participation_pct: Number(input.participation_pct),
    train_bars: rolling ? Number(input.train_bars) : 0, test_bars: rolling ? Number(input.test_bars) : 0,
  };
  const windows = rolling ? Math.ceil((bars - settings.train_bars) / settings.test_bars) : 0;
  const issue = () => {
    if (!Number.isInteger(days) || days < 1 || days > 1096 || input.end > yesterday || input.start < "2000-01-01")
      return t("请选择截至昨天的 1 至 1096 天（UTC）。", "Choose 1 to 1,096 days ending by yesterday (UTC).");
    if (bars > 10000 || bars * count * input.symbols.length > 50000)
      return t("每个品种最多 10,000 根，品种、组合与根数的乘积最多 50,000。", "Limit each market to 10,000 bars and bars × markets × combinations to 50,000.");
    for (const field of Object.keys(limits) as Cost[]) {
      if (!rolling && (field === "train_bars" || field === "test_bars")) continue;
      const [min, max] = limits[field], n = settings[field];
      if (!input[field].trim() || !Number.isFinite(n) || n < min || n > max || (field.endsWith("_bars") && !Number.isInteger(n)))
        return t("请检查执行参数及窗口范围，K 线数须为整数。", "Check execution and window limits. Bar counts must be whole numbers.");
    }
    if (rolling && (windows > 24 || bars <= settings.train_bars + settings.delay_bars))
      return t("最多 24 个验证窗口。训练后剩余的 K 线数须超过延迟。", "Use up to 24 test windows. Leave more bars than the delay after training.");
  };
  const overload = rolling && windows * settings.train_bars * count * input.symbols.length > 100000;
  return { settings, days, bars, windows, error: issue() ?? (overload
    ? t("重叠训练量超出上限，请缩短训练窗口或加长验证窗口。", "Too many overlapping bars. Shorten training or extend the test window.")
    : undefined) };
}

export function toPaper(report: Report, symbol: string): StrategySpec {
  const { settings, result } = report;
  return {
    template: settings.template, symbol,
    budget: new Decimal(settings.budget).div(settings.symbols.length).toDecimalPlaces(6, Decimal.ROUND_DOWN).toFixed(),
    params: { ...result.params, quantity: result.quantities[symbol] },
  };
}

// Only typed numeric data enters the spreadsheet. JSON preserves the full report.
export function curveCsv(curve: Point[]) {
  return ["bar_open_utc_seconds,close_equity_usdt,close_benchmark_usdt,drawdown_pct",
    ...curve.map(p => [p.ts, p.equity, p.benchmark, p.drawdown_pct].map(x => Number.isFinite(x) ? x : "").join(",")),
  ].join("\r\n");
}
