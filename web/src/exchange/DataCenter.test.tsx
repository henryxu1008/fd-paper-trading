import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import DataCenter from "./DataCenter";
import { btc, quotes, wallet } from "./fixtures.testdata";
import type { History, RecordingReport } from "./historyData";

const api = vi.hoisted(() => ({ get: vi.fn() }));
const setData = vi.hoisted(() => vi.fn());
const subscribeCrosshairMove = vi.hoisted(() => vi.fn());
vi.mock("../api/client", () => ({ api }));
vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  createChart: () => ({
    addCandlestickSeries: () => ({ setData }), subscribeCrosshairMove,
    timeScale: () => ({ fitContent: vi.fn() }), remove: vi.fn(),
  }),
}));

const midnight = Date.UTC(2026, 7, 15) / 1000;
const recorded: RecordingReport = {
  symbol: btc.symbol, source: "binance_spot", reference: null, mode: "recorded",
  start: midnight - 450, stop: midnight + 450, step: 1, expected: 900, closed: 0,
  observed: 898, usable: 897, unverified_depth: 3, missing: 2,
  gaps: [{ start: midnight - 1, stop: midnight + 1, count: 2 }],
};
const reference = { ...btc, symbol: "XAUUSD", category: "commodities", base: "XAU", quote: "USD",
  source: "yahoo_reference", reference: "GC=F" };
const closed: RecordingReport = {
  ...recorded, source: "yahoo_reference", reference: "GC=F", symbol: reference.symbol, step: 60,
  expected: 0, closed: 15, observed: 0, usable: 0, missing: 0, gaps: [], unverified_depth: 0,
};
const bar = { open: "5", high: "6", low: "4", close: "5", volume: "20" };
const history: History = {
  source: "binance_spot", reference: null, timeframe: "4h", symbol: btc.symbol,
  expected: 4, closed: 0, cached: 1, added: 1, revision: 9, fingerprint: "abc",
  rows: [{ ...bar, time: midnight, revision: 0 }, { ...bar, time: midnight + 43200, revision: 9 }],
  missing: [midnight + 14400, midnight + 28800],
  gaps: [{ start: midnight + 14400, stop: midnight + 43200, count: 2 }],
  batches: [{ revision: 0, recorded_at: null, count: 1 }, { revision: 9, recorded_at: midnight + 86400, count: 1 }],
};
const recording = vi.fn();
const archive = vi.fn();
let cache: QueryClient;

function openPage() {
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/data-center"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        <Routes>
          <Route path="/data-center" element={<DataCenter />} />
          <Route path="/login" element={<p>login</p>} />
        </Routes>
      </ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  useAuth.getState().setToken("tester");
  recording.mockResolvedValue(recorded);
  archive.mockResolvedValue(history);
  api.get.mockImplementation(async (path, options) => {
    if (path.endsWith("/portfolio")) return { data: wallet };
    if (path.endsWith("/markets")) return { data: { ...quotes, source: "public",
      markets: [{ ...btc, source: "binance_spot" }, reference] } };
    if (path.endsWith("/recording-quality")) return { data: await recording(options.params, options.signal) };
    if (path.endsWith("/archive")) return { data: await archive(options.params) };
    throw new Error("Unexpected request " + path);
  });
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it("keeps recording and archive queries behind sign-in", async () => {
  useAuth.getState().logout();
  openPage();
  expect(await screen.findByText("login")).toBeVisible();
  expect(recording).not.toHaveBeenCalled();
  expect(archive).not.toHaveBeenCalled();
});

it("separates recorded, usable and depth-verified samples and pages at the exact UTC boundary", async () => {
  openPage();
  expect(await screen.findByText("99.78%")).toBeVisible();
  expect(screen.getByText("898 / 900")).toBeVisible();
  expect(screen.getByText("897 / 900")).toBeVisible();
  expect(screen.getByText("盘口时间已核实")).toHaveTextContent("894");
  expect(screen.getByText("盘口时间未核实")).toHaveTextContent("3");
  fireEvent.click(screen.getByText("缺失区间 (1)"));
  expect(screen.getByText(/2026-08-14 23:59:59, 2026-08-15 00:00:01\) × 2/)).toBeVisible();
  fireEvent.click(screen.getByText("上一段"));
  await waitFor(() => expect(recording.mock.lastCall?.[0]).toEqual({
    symbol: btc.symbol, minutes: 15, until: recorded.start,
  }));
  await waitFor(() => expect(screen.getByText("回到最新")).toBeEnabled());
  fireEvent.click(screen.getByText("回到最新"));
  await waitFor(() => expect(recording.mock.lastCall?.[0].until).toBeUndefined());
  expect(archive).not.toHaveBeenCalled();
});

it("aborts an old symbol query and avoids claiming coverage or gaps during a closed session", async () => {
  recording.mockImplementationOnce(() => new Promise(() => {})).mockResolvedValueOnce(closed);
  openPage();
  const switchMarket = await screen.findByRole("button", { name: /XAU\/USD/ });
  fireEvent.click(switchMarket);
  expect(await screen.findByText("录制覆盖率")).toHaveTextContent("—");
  expect(recording.mock.calls[0][1].aborted).toBe(true);
  expect(recording.mock.lastCall?.[0].symbol).toBe("XAUUSD");
  expect(screen.getByText("休市")).toHaveTextContent("15");
  expect(screen.queryByText(/缺失区间|盘口时间已核实/)).toBeNull();
  archive.mockResolvedValueOnce({ ...history, source: "yahoo_reference", symbol: "XAUUSD", reference: "GC=F",
    timeframe: "1d", closed: 2, expected: 0, rows: [], missing: [], gaps: [], cached: 0, added: 0, revision: 0, batches: [] });
  fireEvent.click(screen.getByText("只查缓存"));
  expect(await screen.findByText("区间内没有交易日。")).toBeVisible();
  expect(screen.getByText("覆盖率")).toHaveTextContent("—");
  expect(screen.queryByText(/缺失区间|版本未知/)).toBeNull();
  expect(screen.getByText("导出 CSV")).toBeDisabled();
});

it("distinguishes reproducible synthetic quotes, unsupported sources and read failures", async () => {
  recording.mockResolvedValueOnce({ ...closed, mode: "synthetic", source: "local_synthetic", symbol: btc.symbol,
    reference: null, expected: 450, closed: 0, step: 2, usable: 450 })
    .mockResolvedValueOnce({ ...closed, mode: "unavailable", source: "unavailable", closed: 0 })
    .mockRejectedValueOnce(new Error("failed"));
  openPage();
  expect(await screen.findByText("可重现率")).toHaveTextContent("100%");
  expect(screen.queryByText("录制覆盖率")).toBeNull();
  fireEvent.change(screen.getByLabelText("统计时长"), { target: { value: "5" } });
  expect(await screen.findByText("此品种暂无可用的录制源。")).toBeVisible();
  expect(recording.mock.lastCall?.[0].minutes).toBe(5);
  fireEvent.click(screen.getByText("刷新"));
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText(/录制覆盖率|可重现率/)).toBeNull();
});

it("reads only the cache by default and retains gaps and per-batch provenance after explicit backfill", async () => {
  archive.mockResolvedValueOnce({ ...history, added: 0, revision: 0, batches: history.batches.slice(0, 1),
    rows: history.rows.slice(0, 1), missing: [...history.missing, midnight + 43200],
    gaps: [{ start: midnight + 14400, stop: midnight + 57600, count: 3 }] });
  openPage();
  fireEvent.click(await screen.findByText("只查缓存"));
  expect(await screen.findByText("25%")).toBeVisible();
  expect(screen.getByText(/仅显示本机缓存/)).toBeVisible();
  expect(archive.mock.lastCall?.[0].cached_only).toBe(true);
  fireEvent.click(screen.getByText("查询并归档"));
  expect(await screen.findByText("50%")).toBeVisible();
  expect(screen.queryByText(/仅显示本机缓存/)).toBeNull();
  expect(archive.mock.lastCall?.[0].cached_only).toBe(false);
  expect(screen.getByText("本次新增")).toHaveTextContent("1");
  expect(setData.mock.lastCall?.[0].slice(1, 3)).toEqual(history.missing.map(time => ({ time })));
  const move = subscribeCrosshairMove.mock.lastCall![0];
  act(() => move({ time: history.missing[0] }));
  expect(screen.getByText("2026-08-15 04:00").parentElement).toHaveTextContent("缺失");
  expect(screen.queryByText(/O 5\.00/)).toBeNull();
  act(() => move({}));
  expect(screen.getByText("2026-08-15 12:00").parentElement).toHaveTextContent("版本 #9");
  fireEvent.click(screen.getByText(/有缺口，无法用于回测/));
  expect(screen.getByText(/04:00:00, 12:00:00\) × 2/)).toBeVisible();
  fireEvent.click(screen.getByText(/Binance Spot.*版本 #9.*归档批次 \(2\)/));
  expect(screen.getByText("旧数据，版本未知")).toBeVisible();
  expect(screen.getByText("2026-08-16 00:00:00 UTC")).toBeVisible();
  expect(screen.getByText("abc")).toBeVisible();
  fireEvent.change(screen.getByLabelText("周期"), { target: { value: "1d" } });
  expect(screen.queryByText("abc")).toBeNull();
});
