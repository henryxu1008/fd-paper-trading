import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { translate } from "./language";
import Research from "./Research";
import { remember } from "./researchLock";
import Strategies from "./Strategies";
import { curveCsv, dateRange, readPlan, suggestedWindows, toDraft, type Report, type Settings } from "./researchModel";
import type { Definition } from "./strategyInputs";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));

it("reserves validation windows on a short daily preset", () => {
  expect(suggestedWindows({ start: "2026-01-01", end: "2026-01-30", timeframe: "1d" }))
    .toEqual({ train_bars: "24", test_bars: "2" });
});
vi.mock("../api/client", () => ({ api }));
vi.mock("./ResearchCurve", () => ({ ResearchCurve: () => null }));
vi.mock("./EquityCurve", () => ({ EquityCurve: () => null }));

const eth = { ...btc, symbol: "ETHUSDT", price: "2500", base: "ETH" };
const period = { type: "integer" as const, minimum: 1, maximum: 60, default: 10 };
const quantity = { type: "number" as const, minimum: 0.000001, maximum: 999999999 };
const templates: Definition[] = [
  { id: "sma_cross", params: { quantity, fast: period, slow: { ...period, default: 30 } } },
  { id: "dca", params: { quantity, interval_bars: period } },
];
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
  remember(wallet.user.id, null);
  remember("other", null);
  cache.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it("withholds deviation when the original data version can no longer be verified", async () => {
  reports = [saved];
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/deviation")) throw { response: { data: { error: { code: "feed_stale" } } } };
    return get(path);
  });
  openPage();
  fireEvent.click(await screen.findByRole("button", { name: "成交偏差" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("无法核对原始行情版本");
  expect(screen.queryByText("+11.25")).toBeNull();
  api.get.mockImplementation(get);
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(await screen.findByText("+11.25")).toBeVisible();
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
  const plan = (changes: Partial<typeof draft>) => readPlan({ ...draft, ...changes }, templates, settings.end, translate.zh);
  expect(plan({})).toMatchObject({ settings, days: 90, bars: 540, windows: 4 });
  expect(plan({ mode: "in_sample" }).settings).toMatchObject({ train_bars: 0, test_bars: 0 });
  expect(plan({ mode: "holdout", test_bars: "" })).toMatchObject({ windows: 1, settings: { train_bars: 180, test_bars: 360 } });
  expect(plan({ mode: "holdout", train_bars: "539" }).error).toContain("超过延迟");
  expect(plan({ mode: "rolling", test_bars: "360" }).error).toContain("两个窗口");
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
  fireEvent.change(screen.getByLabelText("交易练习对"), { target: { value: eth.symbol } });
  fireEvent.click(screen.getByRole("link", { name: "带入策略中心" }));
  await screen.findByRole("button", { name: "启动交易练习" });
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

const basket: Settings = {
  ...settings, test_bars: 360, fee_bps: 20,
  companions: [{ template: "dca", grid: { quantity: [0.001], interval_bars: [6, 18] }, weight_pct: 40 }],
};

it("splits weights and counts independent candidates while keeping holdout bars derived from dates", () => {
  const draft = toDraft({ ...basket, replay_of: "saved-version" });
  const test = () => readPlan(draft, templates, settings.end, translate.zh);
  expect(draft.mode).toBe("holdout");
  expect(test().settings).toEqual(basket);
  expect(test()).toMatchObject({ count: 5, split: [{ weight: 60, budget: "600" }, { weight: 40, budget: "400" }] });
  draft.members[1].weight = "100";
  expect(test().error).toContain("权重");
  draft.members[1].weight = "1.2";
  expect(test().error).toContain("权重");
  draft.members[1].weight = "1";
  draft.budget = "999.999999";
  expect(test().error).toContain("10 USDT");
  draft.budget = "1000";
  draft.members[1].values.interval_bars = Array.from({ length: 22 }, (_, n) => n + 1).join(",");
  expect(test().error).toContain("总数最多为 24");
});

it("edits and submits an independently tuned portfolio without adding unrequested fields", async () => {
  openPage();
  await screen.findByText("回测计划");
  fireEvent.click(screen.getByRole("button", { name: "添加策略" }));
  const second = within(screen.getByRole("group", { name: "策略 #2" }));
  const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
  change(second.getByLabelText(/权重/), "100");
  expect(screen.getByRole("button", { name: "运行并保存" })).toBeDisabled();
  change(second.getByLabelText(/权重/), "40");
  change(second.getByLabelText(/买入间隔/), "6, 18");
  change(screen.getByLabelText(/手续费/), "20");
  fireEvent.click(screen.getByRole("button", { name: eth.symbol }));
  fireEvent.click(screen.getByRole("button", { name: "单次样本外" }));
  const test = screen.getByLabelText("验证窗口（根）");
  expect(test).toHaveValue("360");
  expect(test).toHaveAttribute("readonly");
  expect(screen.getByText("5 / 24")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "运行并保存" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/research", {
    ...basket, request_id: expect.any(String),
  }, expect.anything()));
});

it("shows per-strategy risk, ranking, fill attribution and replays only the stored input", async () => {
  const validation = { mode: "holdout" as const, candidates: 3, windows: 1, active_windows: 1, switches: 0, mean_gap_pp: 0.1234 };
  const combined: Report = {
    ...saved, id: "combo", settings: { ...basket, replay_of: saved.id }, version: 2,
    result: {
      ...result, engine: "6.2", dataset: [{ symbol: btc.symbol, revision: 3, fingerprint: "aabb", provenance_fingerprint: "7abc8" }],
      members: [
        { ...result, template: "sma_cross", weight_pct: 60, budget: "600",
          validation: { ...validation, flags: ["selection_bias", "degradation"] } },
        { ...result, template: "dca", weight_pct: 40, budget: "400",
          ranking: [{ ...stats, params: { quantity: 0.001, interval_bars: 6 } }],
          validation: { ...validation, active_windows: 0, mean_gap_pp: null, candidates: 2, flags: ["no_trades"] } },
      ],
      trades: [{ ts: 100, signal_ts: 90, member: 1, symbol: btc.symbol, side: "BUY", quantity: 0.001, requested: 0.001,
        price: 50100, fee: 0.05, slippage: 0.1, realized: null }],
    },
  };
  reports = [combined, saved];
  openPage();
  expect(await screen.findByText("+0.1234")).toBeVisible();
  expect(screen.getByText("复算来源 · v1")).toBeVisible();
  expect(screen.queryByRole("link", { name: "带入策略中心" })).toBeNull();
  fireEvent.click(screen.getByText(/数据版本/));
  expect(screen.getByText("BTCUSDT · v3")).toBeVisible();
  expect(screen.getByText("7abc8")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /#2 定期买入/ }));
  expect(screen.getByText(/没有训练和验证都发生成交/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "参数优化" }));
  expect(screen.getByText(/买入间隔（K 线数） 6/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "回测成交" }));
  expect(screen.getByRole("cell", { name: "#2 定期买入" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "复用设置" }));
  expect(screen.getByRole("button", { name: "单次样本外" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByLabelText(/买入间隔/)).toHaveValue("6, 18");
  fireEvent.change(screen.getByLabelText(/手续费/), { target: { value: "3" } });
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "feed_stale" } } } });
  fireEvent.click(screen.getByRole("button", { name: "固定数据复算" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("缓存数据缺失");
  expect(api.post).toHaveBeenCalledWith("/exchange/research", { ...basket, replay_of: combined.id,
    request_id: expect.any(String) }, expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "固定数据复算" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[0][1]).toEqual(api.post.mock.calls[1][1]);
});

function mockReceipt(data: object) {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string) =>
    path.includes("/research/requests/") ? { data } : get(path));
}

it("restores a locked portfolio and resumes only by explicit request after a lost response", async () => {
  const experiment_lock = "a".repeat(64);
  mockReceipt({ state: "unknown" });
  api.post.mockResolvedValueOnce({ data: { experiment_lock } }).mockRejectedValueOnce(new Error("offline"));
  openPage();
  fireEvent.click(await screen.findByRole("button", { name: eth.symbol }));
  fireEvent.click(screen.getByRole("button", { name: "锁定实验" }));
  await screen.findByRole("button", { name: "运行锁定实验" });
  expect(screen.getByLabelText(/手续费/)).toBeDisabled();
  const request = api.post.mock.calls[0][1];
  expect(request).toEqual({ ...settings, request_id: expect.any(String) });
  cleanup();
  cache.clear();
  openPage();
  fireEvent.click(await screen.findByRole("button", { name: "运行锁定实验" }));
  const resume = await screen.findByRole("button", { name: "按原请求继续" });
  await waitFor(() => expect(resume).toBeEnabled());
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1]).toEqual({ ...request, experiment_lock });
  fireEvent.click(resume);
  await screen.findByText("样本外结果");
  expect(api.post.mock.calls[2][1]).toEqual(api.post.mock.calls[1][1]);
  expect(screen.getByLabelText(/手续费/)).toBeEnabled();
  expect(sessionStorage.getItem("fd-exchange-research-v1:" + wallet.user.id)).toBeNull();
});

it("opens a saved receipt after restart without issuing another calculation", async () => {
  const experiment_lock = "b".repeat(64);
  mockReceipt({ state: "saved", id: saved.id, version: 1, experiment_lock });
  reports = [saved];
  remember(wallet.user.id, { settings, request_id: crypto.randomUUID(), experiment_lock, submitted: true });
  openPage();
  fireEvent.click(await screen.findByRole("button", { name: "查看已保存报告" }));
  await screen.findByRole("button", { name: "锁定实验" });
  expect(api.post).not.toHaveBeenCalled();
});

it("ignores another account's lock and locally malformed settings", async () => {
  const run = { settings, request_id: crypto.randomUUID(), experiment_lock: "c".repeat(64), submitted: true };
  remember("other", run);
  remember(wallet.user.id, { ...run, settings: { ...settings, replay_of: "unexpected" } });
  openPage();
  await screen.findByRole("button", { name: "锁定实验" });
  expect(api.get.mock.calls.every(([path]) => !path.includes("/requests/"))).toBe(true);
  expect(api.post).not.toHaveBeenCalled();
});

it("monitors overdue and paused strategies independently of copy plans and bots", async () => {
  const get = api.get.getMockImplementation()!;
  const row = { origin: "strategy", template: "dca", status: "RUNNING", symbol: btc.symbol,
    version: 2, pnl: "3.15", fresh: true, last_bar: wallet.time - 14400 };
  api.get.mockImplementation(async (path: string) => path.endsWith("/portfolio")
    ? { data: { ...wallet, copies: [
      { ...row, id: "due" }, { ...row, id: "paused", status: "PAUSED", symbol: eth.symbol },
      { ...row, id: "copy", origin: "copy" }, { ...row, id: "bot", origin: "bot" },
    ] } } : get(path));
  openPage();
  const summary = await screen.findByText(/练习策略监控/);
  await waitFor(() => expect(summary).toHaveTextContent("运行中 1 · 已暂停 1 · 待更新 1"));
  fireEvent.click(summary);
  expect(screen.getByText(/BTCUSDT · 定期买入 v2/)).toBeVisible();
  expect(screen.getByRole("link", { name: "管理练习策略" })).toHaveAttribute("href", "/strategies?tab=mine");
  expect(api.post).not.toHaveBeenCalled();
});
