import { eventLabel, type Translate } from "./language";
import type { EventKind, Origin, Template } from "./types";

export function templateName(template: Template, t: Translate) {
  switch (template) {
    case "sma_cross": return t("均线交叉", "SMA cross");
    case "macd_cross": return t("MACD 交叉", "MACD cross");
    case "rsi_reversion": return t("RSI 回归", "RSI reversion");
    case "bollinger_breakout": return t("布林带突破", "Bollinger breakout");
    case "dca": return t("定期买入", "DCA");
  }
}

export function strategySummary(template: Template, p: Record<string, number>, t: Translate) {
  const values = {
    sma_cross: [p.fast, p.slow],
    macd_cross: [p.fast, p.slow, p.signal],
    rsi_reversion: [p.period, p.oversold, p.overbought],
    bollinger_breakout: [p.period, p.std_mult],
    dca: [p.interval_bars * 4 + "h"],
  };
  return templateName(template, t) + " · " + values[template].join("/");
}

export function automationEvent(kind: EventKind, origin: Origin | undefined, t: Translate) {
  if (origin === "strategy" || origin === "bot") {
    switch (kind) {
      case "COPY_START": return t("启动策略", "Start strategy");
      case "COPY_PAUSE": return t("暂停策略", "Pause strategy");
      case "COPY_RESUME": return t("恢复策略", "Resume strategy");
      case "COPY_EXIT": return t("申请结束策略", "Strategy exit requested");
      case "COPY_STOP": return t("策略结算", "Strategy settled");
      case "COPY_BUY": return t("策略买入", "Strategy buy");
      case "COPY_SELL": return t("策略卖出", "Strategy sell");
      case "COPY_SKIP": return t("策略跳过买入", "Strategy buy skipped");
    }
  }
  if (origin === "trader") {
    if (kind === "COPY_BUY") return t("社区跟单买入", "Trader copy buy");
    if (kind === "COPY_SELL") return t("社区跟单卖出", "Trader copy sell");
  }
  return t(...eventLabel[kind]);
}
