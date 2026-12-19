import { fmt, utc } from "./format";
import type { Candle, Interval, Market } from "./types";
import type { Translate } from "./language";

export type HistoryBar = Omit<Candle, "volume"> & { volume: string };
export interface History {
  source: "binance_spot" | "yahoo_reference" | "local_synthetic";
  reference: string | null;
  symbol: string;
  timeframe: Interval;
  fingerprint: string;
  rows: HistoryBar[];
  expected: number;
  cached: number;
  missing: number[];
}

export function health(m: Market, stale: boolean, t: Translate) {
  const status = stale ? "stale" : m.quality;
  switch (status) {
    case "ok": return t("正常", "Healthy");
    case "closed": return t("休市", "Closed");
    case "anomaly": return t("报价异常", "Anomaly");
    case "unavailable": return t("无数据源", "No feed");
    case "stale": return t("已延迟", "Delayed");
    default: return t("等待报价", "Waiting");
  }
}

export function provider(source: Market["source"] | "local_synthetic", t: Translate) {
  switch (source) {
    case "local_synthetic": return t("本机合成", "Synthetic");
    case "binance_spot": return "Binance Spot";
    case "yahoo_reference": return "Yahoo Finance";
    default: return "—";
  }
}

export function qualityClass(m: Market, stale: boolean) {
  if (stale || m.quality === "stale" || m.quality === "anomaly") return "down";
  return m.quality === "ok" ? "up" : "";
}

export function csv(history: History) {
  const { source, symbol, timeframe, rows, reference } = history;
  // All text values come from the fixed catalogue. Prices retain their stored precision.
  const header = source === "yahoo_reference" ? "session_date" : "time_utc";
  return ["source,reference,symbol,interval," + header + ",open,high,low,close,volume",
    ...rows.map(b => [source, reference, symbol, timeframe,
      source === "yahoo_reference" ? utc(b.time, true).slice(0, 10) : new Date(b.time * 1000).toISOString(),
      b.open, b.high, b.low, b.close, b.volume].join(","))].join("\r\n");
}

export function coverage(h: History) {
  return h.expected ? fmt(h.rows.length / h.expected * 100, 2, true) + "%" : "—";
}
