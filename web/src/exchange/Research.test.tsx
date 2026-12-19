import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { translate } from "./language";
import Research from "./Research";
import Strategies from "./Strategies";
import { curveCsv, dateRange, readPlan, toDraft, type Report, type Settings } from "./researchModel";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./ResearchCurve", () => ({ ResearchCurve: () => null }));
vi.mock("./EquityCurve", () => ({ EquityCurve: () => null }));

const eth = { ...btc, symbol: "ETHUSDT", price: "2500", base: "ETH" };
const period = { type: "integer", minimum: 1, maximum: 60, default: 10 };
const quantity = { type: "number", minimum: 0.000001, maximum: 999999999 };
const templates = [{ id: "sma_cross", params: { quantity, fast: period, slow: { ...period, default: 30 } } }];
const settings: Settings = {
  symbols: [btc.symbol, eth.symbol], ...dateRange(quotes.time, 90), timeframe: "4h", template: "sma_cross",
  budget: "1000", grid: { quantity: [0.001], fast: [8, 10, 12], slow: [30] },
  objective: "return_pct", fee_bps: 10, slippage_bps: 5, participation_pct: 1, delay_bars: 1,
  train_bars: 180, test_bars: 90,
};
const point = { ts: quotes.time - 86400, equity: 1050, benchmark: 1030, drawdown_pct: 0 };
const stats = {
  return_pct: 5, drawdown_pct: 0, sharpe: 3.5, trade_count: 2, sortino: null, calmar: null,
  annualized_pct: null, win_rate_pct: 100, profit_factor: null, benchmark_pct: 3, excess_pct: 2,
  initial: 1000, final: 1050, fees: 2.1, slippage: 1, rejected: 1, partial: 0,
};
const params = { quantity: 0.001, fast: 8, slow: 30 };
const result = {
  stats, curve: [point], params, quantities: { BTCUSDT: 0.001, ETHUSDT: 0.02 }, trades: [],
  ranking: [{ ...stats, params }], monthly: [{ month: "2026-12", return_pct: 5, benchmark_pct: 3, drawdown_pct: 0 }],
  windows: [{ train_start: 10000, train_end: 20000, test_start: 30000, test_end: 40000, params,
    train_return_pct: 8, return_pct: 5, drawdown_pct: 0 }],
};
const saved: Report = {
  settings, id: "a", version: 1, source: "local_synthetic", created_at: wallet.time, fingerprint: "abcd", result,
};

let cache: QueryClient;
let reports: Report[];

function openPage() {
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/research"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        <Routes>
          <Route path="/research" element={<Research />} />
          <Route path="/strategies" element={<Strategies />} />
          <Route path="/login" element={<p>login</p>} />
        </Routes>
      </ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  reports = [];
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  useAuth.getState().setToken("tester");
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/markets")) return { data: { ...quotes, markets: [btc, eth] } };
    if (path.endsWith("/portfolio")) return { data: wallet };
    if (path.endsWith("/strategies")) return { data: {
      templates, symbols: [btc.symbol, eth.symbol], interval: 14400, days: 21, fee: "0.001", scan_limit: 24,
    } };
    if (path.endsWith("/research")) return {
      data: { items: reports.map(({ result: r, ...metadata }) => ({ ...metadata, stats: r.stats })) },
    };
    if (path.endsWith("/deviation")) return { data: { fills: 1, matched: 1, mean_bps: 11.25,
      rows: [{ symbol: btc.symbol, time: point.ts, side: "BUY", price: 50001, expected: 50000, bps: 11.25 }] } };
    return { data: reports.find(r => path.endsWith("/" + r.id)) };
  });
  api.post.mockImplementation(async (path: string) => {
    if (path.endsWith("/backtest")) return { data: {
      initial: "500", equity: [500, 510], return_pct: 2, drawdown_pct: 0, trades: 1, position: "0.02",
      start: wallet.time - 21 * 86400, end: wallet.time, interval: 14400, source: "local_synthetic",
    } };
    reports = [saved];
    return { data: saved };
  });
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it("requests no reports before sign-in", async () => {
  useAuth.getState().logout();
  openPage();
  expect(await screen.findByText("login")).toBeVisible();
  expect(api.get.mock.calls.every(([path]) => path.endsWith("/markets"))).toBe(true);
});

it("uses inclusive UTC dates, validates work limits and exports numeric curves", () => {
  const now = Date.parse("2024-03-01T00:01:00Z") / 1000;
  expect(dateRange(now, 2)).toEqual({ start: "2024-02-28", end: "2024-02-29" });
  const draft = toDraft(settings);
  const plan = (changes: Partial<typeof draft>) => readPlan({ ...draft, ...changes }, settings.grid, 3, settings.end, translate.zh);
  expect(plan({})).toMatchObject({ settings, days: 90, bars: 540, windows: 4 });
  expect(plan({ rolling: false }).settings).toMatchObject({ train_bars: 0, test_bars: 0 });
  expect(plan({ timeframe: "15m" }).error).toContain("50,000");
  expect(plan({ test_bars: "10" }).error).toContain("24");
  expect(plan({ timeframe: "1h", train_bars: "2136", test_bars: "1" }).error).toContain("重叠训练");
  expect(plan({ end: "2100-01-01" }).error).toContain("1096");
  expect(plan({ delay_bars: "1.5" }).error).toContain("整数");
  expect(curveCsv([point])).toBe("bar_open_utc_seconds,close_equity_usdt,close_benchmark_usdt,drawdown_pct\r\n" + point.ts + ",1050,1030,0");
});

it("saves the submitted grid, handles missing history and retries the same request without implicit funding", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "feed_stale" } } } });
  openPage();
  await screen.findByText("回测计划");
  expect(api.post).not.toHaveBeenCalled();
  const run = screen.getByRole("button", { name: "运行并保存" });
  const fast = screen.getByLabelText("快线周期");
  fireEvent.change(fast, { target: { value: "8,8" } });
  expect(run).toBeDisabled();
  fireEvent.change(fast, { target: { value: "8，10，12" } });
  fireEvent.click(screen.getByRole("button", { name: eth.symbol }));
  fireEvent.click(run);
  expect(within(await screen.findByRole("alert")).getByRole("link")).toHaveAttribute("href", "/data-center");
  expect(api.post).toHaveBeenCalledWith("/exchange/research", { ...settings, request_id: expect.any(String) }, { timeout: 120000 });
  fireEvent.click(run);
  await screen.findByText("样本外结果");
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  expect(screen.getByText("2026-12")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "参数优化" }));
  expect(screen.getByText("最后训练窗口排名")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "成交偏差" }));
  expect(await screen.findByText("+11.25")).toBeVisible();
  fireEvent.change(screen.getByLabelText("模拟交易对"), { target: { value: eth.symbol } });
  fireEvent.click(screen.getByRole("link", { name: "带入策略中心" }));
  await screen.findByRole("button", { name: "启动模拟交易" });
  expect(api.post).toHaveBeenLastCalledWith("/exchange/strategies/backtest", {
    template: "sma_cross", symbol: eth.symbol, budget: "500", params: { ...params, quantity: 0.02 },
  }, expect.anything());
  expect(api.post).toHaveBeenCalledTimes(3);
});

it("compares saved versions without rerunning them and restores only on demand", async () => {
  reports = [{ ...saved, id: "b", version: 2, fingerprint: "efgh",
    result: { ...result, stats: { ...stats, return_pct: 1.5 } } }, saved];
  openPage();
  await screen.findByText("+1.50%");
  fireEvent.change(screen.getByLabelText("对比报告"), { target: { value: "a" } });
  expect(screen.getByText(/数据指纹不同/)).toBeVisible();
  expect(screen.getByRole("button", { name: eth.symbol })).toHaveAttribute("aria-pressed", "false");
  fireEvent.change(screen.getByLabelText("历史报告"), { target: { value: "a" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "复用设置" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "复用设置" }));
  expect(screen.getByRole("button", { name: eth.symbol })).toHaveAttribute("aria-pressed", "true");
  expect(api.post).not.toHaveBeenCalled();
});
