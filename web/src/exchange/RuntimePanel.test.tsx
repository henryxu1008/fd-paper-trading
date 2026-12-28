import { afterEach, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RuntimePanel, type Platform } from "./RuntimePanel";
import { useLanguage } from "./language";

afterEach(() => {
  cleanup();
  useLanguage.getState().set("zh");
});

function show(fields: Partial<Platform["jobs"][string]>) {
  const client = new QueryClient();
  const jobs: Platform["jobs"] = { settlement: {
    status: "ok", last_ok: null, runs: 2, duration_ms: 60, skipped: 2, failures: 0, ...fields,
  } };
  render(<QueryClientProvider client={client}>
    <RuntimePanel admin="fixture" platform={{ jobs, cache: {}, compute: {}, alerts: [] }}
      status={{ ok: "OK", stopped: "Stopped", starting: "Starting", error: "Error", delayed: "Delayed" }}
      access={{ email: "", manage: false, exportMetrics: false, refresh() {} }} />
  </QueryClientProvider>);
}

const value = (label: string) => screen.getByText(label).nextElementSibling?.textContent;

it("distinguishes scheduler skips, long runs and delayed starts", () => {
  useLanguage.getState().set("en");
  show({ max_duration_ms: 2750, max_start_gap_ms: 6120, overruns: 1 });
  expect(value("Longest run")).toBe("2,750 ms");
  expect(value("Longest start gap")).toBe("6,120 ms");
  expect(value("Runs over interval")).toBe("1");
  expect(value("Skipped")).toBe("2");
});

it("keeps missing fields distinct from zero on legacy servers", () => {
  show({});
  expect(value("本次耗时")).toBe("60 ms");
  for (const label of ["最长耗时", "最长启动间隔", "超周期次数"]) expect(value(label)).toBe("—");
});

it("waits for a second run before presenting a start interval", () => {
  useLanguage.getState().set("ja");
  show({ runs: 1, max_duration_ms: 60, max_start_gap_ms: 0, overruns: 0 });
  expect(value("最長所要時間")).toBe("60 ms");
  expect(value("最長開始間隔")).toBe("—");
  expect(value("周期超過回数")).toBe("0");
});
