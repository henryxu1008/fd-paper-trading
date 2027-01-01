import Decimal from "decimal.js";
import { amount, signed, utc } from "./format";
import { fillText } from "./locales/fillChannels";
import { useT } from "./language";
import type { CopyPlan } from "./types";

// Watchlists are bookmarks. Include paused and unwinding plans until the budget is returned.
export const fundedCopies = (rows: CopyPlan[] = []) =>
  rows.filter(p => p.origin !== "strategy" && p.origin !== "bot");

export function CopyPerformance({ plan: p }: { plan: CopyPlan }) {
  const t = useT();
  const net = new Decimal(p.pnl);
  const roi = net.times(100).div(p.budget).toFixed(2);
  const gross = net.plus(p.fees);
  const unrealized = net.minus(p.realized_pnl);
  const waiting = p.diagnostics?.[0]?.status === "waiting";
  return <details className="copy-performance">
    <summary>{t("我的策略表现", "My strategy performance")} · {signed(roi)}% · {t("启动时间", "Started")} {utc(p.started_at, true)} UTC</summary>
    <dl>
      <div><dt>{t("手续费前损益", "P&L before fees")}</dt><dd>{signed(gross.toFixed(), 4)}</dd></div>
      <div><dt>{t("累计手续费", "Total fees")}</dt><dd>{amount(p.fees)}</dd></div>
      <div><dt>{t("已实现净损益", "Realized net P&L")}</dt><dd>{signed(p.realized_pnl, 4)}</dd></div>
      <div><dt>{t("持仓净损益", "Open net P&L")}</dt><dd>{signed(unrealized.toFixed(), 4)}</dd></div>
    </dl>
    <p>{t("按本计划启动后的实际站内成交和最新估值计算。净损益已扣手续费，收益率以初始预算为基准。",
      "Uses this plan’s site fills and latest valuation since launch. Net P&L includes fees. Return is based on the initial budget.")}</p>
    {p.status === "RUNNING" && p.next_signal_at && <p>
      {waiting ? t("等待信号数据", "Waiting for signal data") : t("下次信号检查", "Next signal check")} · {utc(p.next_signal_at, true)} UTC
    </p>}
    {p.channel && <>
      <p>{fillText(t)("limit")} · {amount(p.channel.slippage_pct)}%</p>
      {p.channel.positions.map(lot => <dl key={lot.slot}>
        <div><dt>{lot.side === "LONG" ? t("多仓", "Long") : t("空仓", "Short")} · {lot.leverage}×</dt><dd>{amount(lot.quantity)}</dd></div>
        <div><dt>{t("开仓价", "Entry price")}</dt><dd>{amount(lot.entry_price)}</dd></div>
        <div><dt>{t("保证金", "Margin")}</dt><dd>{amount(lot.margin)}</dd></div>
        <div><dt>{t("资金费", "Funding")}</dt><dd>{signed(lot.funding, 6)}</dd></div>
        <div><dt>{t("预估强平价", "Est. liquidation")}</dt><dd>{amount(lot.liquidation_price)}</dd></div>
      </dl>)}
    </>}
    {p.status === "PAUSED" && <p>{p.channel ? fillText(t)("exits") : t("暂停期间不跟随新信号，保护条件仍然生效。", "New signals are paused. Protective exits remain active.")}</p>}
    {(p.status === "SELLING" || p.status === "EXITING") && <p>{t("等待有效盘口完成卖出。", "Waiting for executable bids to finish selling.")}</p>}
  </details>;
}
