import { fmt, utc } from "./format";
import type { Candle, Interval, Market } from "./types";
import type { Translate } from "./language";

export type Gap = { start: number; stop: number; count: number };
export type HistoryBar = Omit<Candle, "volume"> & { volume: string; revision: number };
export interface History {
  source: Exclude<Market["source"], "waiting" | "unavailable" | undefined> | "local_synthetic";
  reference: string | null;
  symbol: string;
  timeframe: Interval;
  fingerprint: string;
  rows: HistoryBar[];
  expected: number;
  closed: number;
  cached: number;
  added: number;
  missing: number[];
  gaps: Gap[];
  revision: number;
  batches: { revision: number; recorded_at: number | null; count: number }[];
}

export interface RecordingReport {
  symbol: string;
  source: History["source"] | "unavailable";
  reference: string | null;
  mode: "recorded" | "synthetic" | "unavailable";
  start: number;
  stop: number;
  step: number;
  expected: number;
  closed: number;
  observed: number;
  usable: number;
  unverified_depth: number;
  missing: number;
  gaps: Gap[];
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
    case "hyperliquid_xyz": return "Hyperliquid xyz";
    case "gtrade_fx": return "gTrade FX";
    case "yahoo_reference": return "Yahoo Finance";
    default: return "—";
  }
}

export function strategyFeed(source: string | undefined, t: Translate) {
  if (source === "public" || source === "binance_spot") return "Binance Spot";
  if (source === "trial_quotes") return t("公开行情", "Public quotes");
  if (source === "hyperliquid_xyz" || source === "gtrade_fx") return provider(source, t);
  return t("模拟行情", "Synthetic");
}

export function revisionLabel(id: number, t: Translate) {
  return id ? t("版本", "Revision") + " #" + id : t("旧数据，版本未知", "Legacy, revision unknown");
}

export function qualityClass(m: Market, stale: boolean) {
  if (stale || m.quality === "stale" || m.quality === "anomaly") return "down";
  return m.quality === "ok" ? "up" : "";
}

export function csv(history: History) {
  const { source, symbol, timeframe, rows, reference } = history;
  // All text values come from the fixed catalogue. Prices retain their stored precision.
  const header = source === "yahoo_reference" ? "session_date" : "time_utc";
  return ["source,reference,symbol,interval," + header + ",open,high,low,close,volume,revision",
    ...rows.map(b => [source, reference, symbol, timeframe,
      source === "yahoo_reference" ? utc(b.time, true).slice(0, 10) : new Date(b.time * 1000).toISOString(),
      b.open, b.high, b.low, b.close, b.volume, b.revision].join(","))].join("\r\n");
}

export function coverage(count: number, expected: number) {
  return expected ? fmt(count / expected * 100, 2, true) + "%" : "—";
}
