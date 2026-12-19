import { describe, expect, it } from "vitest";
import { coverage, csv, health, provider, qualityClass, type History } from "./historyData";
import type { Market } from "./types";

const fixture: History = {
  source: "binance_spot", symbol: "BTCUSDT", timeframe: "1h", reference: null,
  fingerprint: "abc", cached: 0, expected: 2, missing: [3600],
  rows: [{ time: 0, open: "1.23450000", high: "2", low: "1", close: "2", volume: "10.05000000" }],
};

describe("historical data", () => {
  it("keeps exact prices, timestamps and gaps on CSV download", () => {
    expect(coverage(fixture)).toBe("50%");
    expect(coverage({ ...fixture, rows: [], expected: 0 })).toBe("—");
    const lines = csv(fixture).split("\r\n");
    expect(lines).toHaveLength(2);
    expect(lines[1]).toBe("binance_spot,,BTCUSDT,1h,1970-01-01T00:00:00.000Z,1.23450000,2,1,2,10.05000000");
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
