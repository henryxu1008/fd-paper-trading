import { replaceEqualDeep } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import type { Interval, Market, Snapshot } from "./types";

export function currentQuote(m: Market) {
  return m.open && !!m.observed_at && (!m.quality || m.quality === "ok") &&
    m.source !== "waiting" && m.source !== "unavailable";
}

// The trial feed ages independently of account traffic. Never extend its
// lifetime on a duplicate/older frame, or compare server UTC with device UTC.
export function trialQuote(m: Market, elapsed: number): Market {
  if (!m.observed_at) return m;
  if (m.source !== "binance_spot" && m.source !== "gtrade_fx" && m.source !== "hyperliquid_xyz")
    return { ...m, source: "unavailable", open: false, quality: "unavailable", observed_at: 0 };
  if (m.age_seconds == null || m.age_seconds < 0 || !Number.isFinite(m.age_seconds))
    return { ...m, open: false, quality: "stale" };
  const age = m.age_seconds + elapsed;
  const expired = currentQuote(m) && age > (m.source === "gtrade_fx" ? 10 : 5);
  return expired ? { ...m, age_seconds: age, open: false, quality: "stale" } :
    elapsed ? { ...m, age_seconds: age } : m;
}

export function useQuoteClock(snapshot?: Snapshot) {
  const trial = snapshot?.source === "trial_quotes";
  const received = useMemo(() => Date.now(), [snapshot]);
  const [now, tick] = useState(Date.now);
  useEffect(() => {
    if (!trial) return;
    const timer = window.setInterval(() => tick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [trial, received]);
  const elapsed = Math.max(0, Math.floor((now - received) / 1000));
  return useMemo(() => !trial ? snapshot :
    { ...snapshot, markets: snapshot.markets.map(m => trialQuote(m, elapsed)) }, [trial, snapshot, elapsed]);
}

export function matchesMarket(data: Snapshot, symbol: string | undefined, timeframe: Interval) {
  if (!symbol) return !data.detail;
  return data.detail?.symbol === symbol && data.detail.timeframe === timeframe &&
    data.markets.some(m => m.symbol === symbol);
}

// Compare at the cache write, not when a fetch starts. The HTTP fallback and
// socket share this query per symbol and interval. Public commits can share a tick.
export function latestMarket(previous: unknown, incoming: unknown): Snapshot {
  const old = previous as Snapshot | undefined, next = incoming as Snapshot;
  if (old && old.source === next.source && old.detail?.symbol === next.detail?.symbol &&
      old.detail?.timeframe === next.detail?.timeframe &&
      (old.time > next.time || (old.time === next.time && (old.revision ?? 0) > (next.revision ?? 0)))) return old;
  return replaceEqualDeep(old, next);
}
