import Decimal from "decimal.js";
import { validAmount } from "./estimate";
import { utc } from "./format";
import type { Translate } from "./language";
import { parseInputs, type Definition, type Grid, type Inputs } from "./strategyInputs";
import type { StrategySpec, Template } from "./types";

export const barsPerDay = { "15m": 96, "1h": 24, "4h": 6, "1d": 1 };
export const limits = {
  fee_bps: [0, 100], slippage_bps: [0, 500], delay_bars: [1, 10],
  participation_pct: [0.01, 100], train_bars: [1, 10000], test_bars: [1, 10000],
} as const;
export type Cost = keyof typeof limits;
export type Objective = "return_pct" | "sharpe" | "drawdown_pct";
type Mode = "in_sample" | "holdout" | "rolling";
interface Companion { template: Template; grid: Grid; weight_pct: number }
export interface Settings extends Record<Cost, number> {
  template: Template; symbols: string[]; budget: string; grid: Grid;
  start: string; end: string; timeframe: keyof typeof barsPerDay; objective: Objective;
  companions?: Companion[];
  replay_of?: string;
  experiment_lock?: string;
}
export interface StrategyDraft { template: Template; values: Inputs; weight: string }
export type Draft = Omit<Settings, Cost | "grid" | "template" | "companions" | "replay_of" | "experiment_lock"> & Record<Cost, string>
  & { mode: Mode; members: StrategyDraft[] };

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
export interface Validation {
  mode: Mode; candidates: number; windows: number; active_windows: number; switches: number; mean_gap_pp: number | null;
  flags: ("in_sample" | "few_windows" | "no_trades" | "selection_bias" | "degradation" | "unstable")[];
}
export interface Selection {
  params: Params; quantities: Record<string, number>; stats: Stats;
  ranking: (Performance & { params: Params })[];
  windows: { train_start: number; train_end: number; test_start: number; test_end: number;
    params: Params; train_return_pct: number; return_pct: number; drawdown_pct: number;
    train_bars?: number; test_bars?: number; trade_count?: number; train_trade_count?: number;
    train_daily_pct?: number; test_daily_pct?: number }[];
}
export interface Member extends Selection {
  template: Template; budget: string; weight_pct: number; validation: Validation; contribution_pp?: number;
}
interface Result extends Selection {
  members?: Member[];
  dataset?: { symbol: string; revision: number; revisions?: number[]; fingerprint: string; provenance_fingerprint?: string }[];
  engine?: string;
  audit?: { protocol: string; experiment: string; output: string; fills: number; windows: number; prefixes: number };
  curve: Point[];
  trades: { ts: number; signal_ts: number; symbol: string; side: "BUY" | "SELL"; quantity: number;
    requested: number; price: number; fee: number; slippage: number; realized: number | null; member?: number }[];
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
  // Reserve validation bars even when a short daily preset cannot fit 45 warm-up bars.
  const train = Math.max(Math.min(45, Math.floor(bars * 0.8)), Math.ceil(bars / 3));
  return { train_bars: String(train), test_bars: String(Math.max(1, Math.ceil((bars - train) / 4))) };
}

export function validationMode(settings: Settings): Mode {
  if (!settings.train_bars) return "in_sample";
  return settings.train_bars + settings.test_bars >= span(settings).bars ? "holdout" : "rolling";
}

export function toDraft(settings: Settings): Draft {
  const { grid, template, companions = [], replay_of: _original, experiment_lock: _lock, ...rest } = settings;
  return {
    ...rest, mode: validationMode(settings),
    members: [{ template, grid, weight_pct: 0 }, ...companions].map(row => ({
      template: row.template, weight: String(row.weight_pct),
      values: Object.fromEntries(Object.entries(row.grid).map(([key, list]) => [key, list.join(", ")])),
    })),
    fee_bps: String(settings.fee_bps), slippage_bps: String(settings.slippage_bps),
    delay_bars: String(settings.delay_bars), participation_pct: String(settings.participation_pct),
    train_bars: String(settings.train_bars || 180), test_bars: String(settings.test_bars || 90),
  };
}

export function allocations({ members, budget }: Draft) {
  const weights = members.map(m => Number(m.weight));
  weights[0] = 100 - weights.slice(1).reduce((sum, w) => sum + w, 0);
  const valid = validAmount(budget);
  return weights.map(weight => ({
    weight, budget: valid && weight > 0 && weight <= 100 ? new Decimal(budget).mul(weight).div(100).toFixed() : "",
  }));
}

export function readPlan(draft: Draft, templates: Definition[], yesterday: string, t: Translate) {
  const { mode, members, ...input } = draft;
  const { days, bars } = span(input);
  const split = allocations(draft);
  const candidates = members.map(({ template, values }, i) => {
    const def = templates.find(m => m.id === template);
    if (!def || Object.keys(def.params).some(key => typeof values[key] !== "string"))
      return { template, count: 0, grid: {}, error: t("此模板已不可用。", "This template is unavailable.") };
    const result = parseInputs(def, values, input.budget, t, Object.values(values).some(v => /[,，、]/.test(v)) ? {
      limit: 24, repeat: t("同一参数的候选值不能重复。", "Use distinct candidates for each parameter."),
      limits: t("请调整组合数量", "Adjust the combination count"),
    } : undefined);
    const insufficient = Number(split[i].budget) < 10;
    return { template, ...result, error: result.error ?? (insufficient
      ? t("每个策略至少分配 10 USDT。", "Allocate at least 10 USDT to each strategy.") : undefined) };
  });
  // Each member tunes its own grid. No cross-member Cartesian product.
  const count = candidates.reduce((sum, c) => sum + c.count, 0);
  const { template, grid } = candidates[0];
  const companions = candidates.slice(1).map((m, i) => ({
    template: m.template, grid: m.grid, weight_pct: split[i + 1].weight,
  }));
  const validate = mode !== "in_sample";
  const settings: Settings = {
    ...input, template, grid, ...(companions.length ? { companions } : {}),
    fee_bps: Number(input.fee_bps), slippage_bps: Number(input.slippage_bps),
    delay_bars: Number(input.delay_bars), participation_pct: Number(input.participation_pct),
    train_bars: validate ? Number(input.train_bars) : 0,
    test_bars: mode === "holdout" ? bars - Number(input.train_bars) : validate ? Number(input.test_bars) : 0,
  };
  const windows = validate ? Math.ceil((bars - settings.train_bars) / settings.test_bars) : 0;
  const issue = () => {
    if (split.some(s => !Number.isInteger(s.weight) || s.weight < 1 || s.weight > 100))
      return t("权重须为正整数，附加策略的权重合计须小于 100%。", "Use positive whole weights. Additional strategies must total less than 100%.");
    const invalid = candidates.findIndex(c => c.error);
    if (invalid >= 0) return (members.length > 1 ? "#" + (invalid + 1) + " · " : "") + candidates[invalid].error;
    if (count > 24) return t("各策略参数组合总数最多为 24。", "Use up to 24 combinations across all strategies.");
    if (!Number.isInteger(days) || days < 1 || days > 1096 || input.end > yesterday || input.start < "2000-01-01")
      return t("请选择截至昨天的 1 至 1096 天（UTC）。", "Choose 1 to 1,096 days ending by yesterday (UTC).");
    if (bars > 10000 || bars * count * input.symbols.length > 50000)
      return t("每个品种最多 10,000 根，品种、组合与根数的乘积最多 50,000。", "Limit each market to 10,000 bars and bars × markets × combinations to 50,000.");
    for (const field of Object.keys(limits) as Cost[]) {
      if (!validate && (field === "train_bars" || field === "test_bars")) continue;
      if (mode === "holdout" && field === "test_bars") continue;
      const [min, max] = limits[field], n = settings[field];
      if (!input[field].trim() || !Number.isFinite(n) || n < min || n > max || (field.endsWith("_bars") && !Number.isInteger(n)))
        return t("请检查执行参数及窗口范围，K 线数须为整数。", "Check execution and window limits. Bar counts must be whole numbers.");
    }
    if (validate && (windows > 24 || bars <= settings.train_bars + settings.delay_bars))
      return t("最多 24 个验证窗口。训练后剩余的 K 线数须超过延迟。", "Use up to 24 test windows. Leave more bars than the delay after training.");
    if (mode === "rolling" && windows < 2)
      return t("滚动验证至少需要两个窗口。请缩短窗口或选择单次样本外。", "Walk-forward needs two windows. Shorten the test or choose a holdout.");
  };
  const overload = validate && windows * settings.train_bars * count * input.symbols.length > 100000;
  return { settings, days, bars, windows, split, count, error: issue() ?? (overload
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
