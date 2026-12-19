import Decimal from "decimal.js";
import { validAmount } from "./estimate";
import { amount } from "./format";
import type { Translate } from "./language";
import type { Market, Template } from "./types";

type Parameter = { type: "integer" | "number"; minimum: number; maximum: number; default?: number };
export type Definition = { id: Template; params: Record<string, Parameter> };
export type Inputs = Record<string, string>;
export type Grid = Record<string, number[]>;

export function defaults(definition: Definition, market?: Market): Inputs {
  // Start with a modest lot and keep the user's size unchanged across price updates.
  const size = market && Number(market.price) > 0
    ? new Decimal(50).div(market.price).toDecimalPlaces(6, Decimal.ROUND_DOWN).toFixed() : "";
  return Object.fromEntries(Object.entries(definition.params).map(([key, rule]) =>
    [key, key === "quantity" ? size : String(rule.default ?? "")]));
}

export const labels: Record<string, [string, string]> = {
  fast: ["快线周期", "Fast period"], slow: ["慢线周期", "Slow period"], period: ["指标周期", "Period"],
  signal: ["信号周期", "Signal period"], std_mult: ["标准差倍数", "Std. deviations"],
  oversold: ["超卖阈值", "Oversold"], overbought: ["超买阈值", "Overbought"],
  interval_bars: ["买入间隔（K 线数）", "Buy interval (bars)"], quantity: ["每次买入", "Buy size"],
};

export function sample(definition: Definition, values: Inputs) {
  const key = Object.keys(values).find(k => definition.params[k].type === "integer");
  if (!key || !validAmount(values[key], 0)) return values;
  const rule = definition.params[key], n = Number(values[key]);
  const step = Math.max(1, Math.round(n / 5));
  const choices = [n - step, n, n + step].filter(v => v >= rule.minimum && v <= rule.maximum
    && (key !== "fast" || v < Number(values.slow)));
  return choices.length > 1 ? { ...values, [key]: choices.join(", ") } : values;
}

export function parseInputs(definition: Definition, values: Inputs, budget: string, t: Translate,
  scan?: { limit: number; repeat: string; limits: string }) {
  const grid: Grid = {}, params: Record<string, number> = {};
  let count = 1;
  const issue = () => {
    for (const [key, rule] of Object.entries(definition.params)) {
      const raw = scan ? values[key].split(/[,，、]/).map(v => v.trim()) : [values[key]];
      if (raw.some(n => !validAmount(n, rule.type === "integer" ? 0 : 6)
        || Number(n) < rule.minimum || Number(n) > rule.maximum)) {
        return t(...labels[key]) + " · " + amount(rule.minimum) + " – " + amount(rule.maximum)
          + (rule.type === "integer" ? t("（整数）", " (whole number)") : "");
      }
      const choices = raw.map(Number);
      if (scan && new Set(choices).size !== choices.length) return t(...labels[key]) + " · " + scan.repeat;
      params[key] = choices[0];
      grid[key] = choices;
      count *= choices.length;
    }
    // Check every cross-pair without building the Cartesian product in the browser.
    if (grid.fast && Math.max(...grid.fast) >= Math.min(...grid.slow))
      return t("快线周期应小于慢线周期。", "Fast period must be shorter than slow.");
    if (grid.oversold && Math.max(...grid.oversold) >= Math.min(...grid.overbought))
      return t("超卖阈值应小于超买阈值。", "Oversold must be below overbought.");
    if (!validAmount(budget) || Number(budget) < 10) return t("策略预算至少为 10 USDT。", "Strategy budget must be at least 10 USDT.");
    if (scan && (count < 2 || count > scan.limit)) return scan.limits + " · 2 – " + scan.limit;
  };
  const error = issue();
  return { grid, params, count, error };
}
