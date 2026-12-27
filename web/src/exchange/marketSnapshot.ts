import { replaceEqualDeep } from "@tanstack/react-query";
import type { Interval, Snapshot } from "./types";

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
