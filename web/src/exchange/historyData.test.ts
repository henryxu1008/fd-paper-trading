import { describe, expect, it } from "vitest";
import { coverage, csv, health, provider, qualityClass, type History } from "./historyData";
import type { Market } from "./types";

const fixture: History = {
  source: "binance_spot", symbol: "BTCUSDT", timeframe: "1h", reference: null,
  fingerprint: "abc", cached: 0, added: 1, expected: 2, closed: 0, missing: [3600],
  gaps: [{ start: 3600, stop: 7200, count: 1 }],
  revision: 42, batches: [{ revision: 42, recorded_at: 9000, count: 1 }],
  rows: [{ time: 0, open: "1.23450000", high: "2", low: "1", close: "2", volume: "10.05000000", revision: 42 }],
};

describe("historical data", () => {
  it("distinguishes zero coverage from an empty trading window", () => {
    expect(coverage(1, 2)).toBe("50%");
    expect(coverage(0, 2)).toBe("0%");
    expect(coverage(0, 0)).toBe("—");
  });
  it("keeps exact prices, timestamps, revisions and gaps on CSV download", () => {
    const lines = csv(fixture).split("\r\n");
    expect(lines).toHaveLength(2);
    expect(lines[0]).toMatch(/volume,revision$/);
    expect(lines[1]).toBe("binance_spot,,BTCUSDT,1h,1970-01-01T00:00:00.000Z,1.23450000,2,1,2,10.05000000,42");
  });
  it("distinguishes vendor trading dates from execution timestamps", () => {
    const result = csv({ ...fixture, source: "yahoo_reference", symbol: "XAUUSD", reference: "GC=F", timeframe: "1d" });
    expect(result).toContain("session_date");
    expect(result).toContain("yahoo_reference,GC=F,XAUUSD,1d,1970-01-01,");
  });
  it("a disconnected client never presents an old quote as healthy", () => {
    const m = { quality: "ok" } as Market;
    const english = (_: string, en: string) => en;
    expect(health(m, true, english)).toBe("Delayed");
    expect(qualityClass(m, true)).toBe("down");
    expect(health({ ...m, quality: "anomaly" }, false, english)).toBe("Anomaly");
    expect(provider("waiting", english)).toBe("—");
  });
});
