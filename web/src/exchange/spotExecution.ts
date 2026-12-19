import Decimal from "decimal.js";
import { validAmount, type estimate } from "./estimate";
import type { Translate } from "./language";
import type { SpotExecution } from "./types";

export type Policy = NonNullable<SpotExecution["time_in_force"]> | "post_only" | "iceberg" | "twap";
export interface ExecutionDraft {
  mode?: Policy; queue: boolean; display: string; slices: string; interval: string;
}

export const standard: ExecutionDraft = { queue: false, display: "", slices: "5", interval: "60" };

const whole = (raw: string, max: number) => /^[1-9]\d{0,3}$/.test(raw) && +raw >= 2 && +raw <= max;

export function modeFor(draft: ExecutionDraft, limit: boolean): Policy {
  if (!limit) return draft.mode === "FOK" ? "FOK" : "IOC";
  return draft.mode ?? "GTC";
}

export function instructions(draft: ExecutionDraft, limit: boolean): SpotExecution {
  const mode = modeFor(draft, limit);
  switch (mode) {
    case "iceberg": return { time_in_force: "GTC", display_quantity: draft.display };
    case "twap": return {
      time_in_force: "GTC",
      twap_slices: whole(draft.slices, 100) ? Number(draft.slices) : undefined,
      twap_interval: whole(draft.interval, 3600) ? Number(draft.interval) : undefined,
    };
    case "FOK":
    case "IOC": return { time_in_force: mode };
    case "post_only": return { time_in_force: "GTC", post_only: true, ...(draft.queue && { queue: true }) };
    case "GTC": return { time_in_force: "GTC", ...(draft.queue && { queue: true }) };
  }
}

export function policyName(plan: SpotExecution, t: Translate) {
  if (plan.post_only) return "Post Only";
  if (plan.display_quantity !== undefined) return t("冰山委托", "Iceberg");
  if (plan.twap_slices) return "TWAP";
  return plan.time_in_force;
}

/** The book is a snapshot. The venue rechecks both price and executable depth when placing. */
export function executionError(plan: SpotExecution, draft: ExecutionDraft, calc: ReturnType<typeof estimate>,
  qty: string, limit: string | undefined, ask: string, fx: string, t: Translate) {
  if (plan.post_only && calc.crossing)
    return t("只挂单价格不可触及对手最优价。", "Post Only must not cross or touch the opposite best price.");
  if (plan.time_in_force === "IOC" && !calc.filled.gt(0))
    return t("当前盘口没有可立即成交的数量。", "No eligible depth for an immediate fill.");
  if (plan.time_in_force === "FOK" && calc.left.gt(0))
    return t("当前盘口不足以全部成交，请调整数量或限价。", "Not enough depth to fill in full. Adjust size or limit.");
  if (draft.mode === "iceberg") {
    if (!validAmount(draft.display) || new Decimal(draft.display).gte(qty))
      return t("展示量须大于零、小于总量，最多 6 位小数。", "Display size must be positive, below the total and have up to 6 decimals.");
    if (new Decimal(draft.display).times(100).lt(qty))
      return t("冰山委托最多拆成 100 笔，请增加展示量。", "Raise display size to keep the iceberg within 100 slices.");
  }
  if (draft.mode === "twap") {
    if (!plan.twap_slices || !plan.twap_interval)
      return t("拆分笔数为 2–100，间隔为 2–3,600 秒，均须为整数。", "Use 2–100 slices and intervals of 2–3,600 seconds, both whole numbers.");
    if (calc.visible.isZero())
      return t("每笔至少需要一个数量单位，请减少拆分笔数。", "Each slice needs at least one lot. Reduce the slice count.");
  }
  if (limit && !calc.selling && (plan.display_quantity || plan.twap_slices)
      && Decimal.min(ask, limit).times(calc.visible).lt(fx))
    return t("每笔买入至少 1 USDT，冰山尾单除外。", "Each buy slice needs at least 1 USDT, except the final iceberg remainder.");
  return "";
}
