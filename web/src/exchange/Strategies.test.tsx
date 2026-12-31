import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { translate } from "./language";
import { messageTitle } from "./messageFormat";
import Leaders from "./Leaders";
import Strategies from "./Strategies";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./EquityCurve", () => ({ EquityCurve: () => null }));

const period = { type: "integer", minimum: 1, maximum: 60, default: 10 };
const quantity = { type: "number", minimum: 0.000001, maximum: 999999999 };
const templates = [
  { id: "sma_cross", params: { quantity, fast: period, slow: { ...period, default: 30 } } },
  { id: "dca", params: { quantity, interval_bars: { ...period, default: 6 } } },
];
const source = {
  id: "abc", symbol: btc.symbol, alias: "Alice", template: "dca", params: { interval_bars: 6 },
  mine: false, holding: true, followers: 0, started_at: wallet.time,
};
const plan = {
  ...source, alias: undefined, leader: "private-id", params: { ...source.params, quantity: 0.001 },
  origin: "strategy", status: "RUNNING", budget: "100", cash: "100", quantity: "0", avg_price: "0",
  equity: "100", pnl: "0", fees: "0", fills: 0, last_bar: wallet.time, fresh: true,
};
const originalShow = HTMLDialogElement.prototype.showModal;
let cache: QueryClient;
let plans: object[];
function LoginRedirect() {
  return <p>{useLocation().state.from}</p>;
}
function renderPage(path: string) {
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        <Routes>
          <Route path="/strategies" element={<Strategies />} />
          <Route path="/copy-trading" element={<Leaders />} />
          <Route path="/login" element={<LoginRedirect />} />
        </Routes>
      </ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useAuth.getState().setToken("local-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  plans = [];
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/markets")) return { data: quotes };
    if (path.endsWith("/portfolio")) return { data: { ...wallet, copies: plans } };
    if (path.endsWith("/strategies")) return { data: {
      templates, symbols: [btc.symbol], interval: 14400, days: 21, fee: "0.001",
    } };
    if (path.endsWith("/traders")) return { data: { items: [source, { ...source, id: "def", alias: "Mine", mine: true }] } };
    return { data: [] };
  });
  api.post.mockImplementation(async (path: string) => {
    if (path.endsWith("/backtest")) return { data: {
      initial: "1000", equity: [1000, 1050], return_pct: 5, drawdown_pct: 2, trades: 2, position: "0.01",
      start: wallet.time - 21 * 86400, end: wallet.time, interval: 14400, source: "local_synthetic",
    } };
    return { data: { id: "plan", replayed: false, event: "COPY_START", execution: { origin: "strategy" } } };
  });
});
afterEach(() => {
  HTMLDialogElement.prototype.showModal = originalShow;
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it.each(["/strategies?tab=mine", "/strategies?tab=versions", "/copy-trading?tab=traders"])("protects %s before loading user data", async path => {
  useAuth.getState().logout();
  renderPage(path);
  expect(await screen.findByText(path)).toBeVisible();
  expect(api.get.mock.calls.every(([url]) => url.endsWith("/markets"))).toBe(true);
  expect(api.post).not.toHaveBeenCalled();
});

function change(label: RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

it.each([true, false])("pages and replays archived strategies read-only (active plans: %s)", async active => {
  plans = active ? [plan] : [];
  const base = "/exchange/strategies/";
  const archive = { symbol: btc.symbol, template: plan.template, version: 1, started_at: wallet.time };
  const observation = { version: 1, bar_end: wallet.time, release: "prior-release", shadow: false,
    digest: "prior-digest", outcome: "filled", signal: "0.001", close: "50000", backtest_qty: "0.001",
    quantity: "0.001", quantity_gap: "0", price: "50000", slippage_bps: "0", fee: "0.05", live: [] };
  const fallback = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string, options?: { params?: { before?: string } }) => {
    if (path === base + "archive") return { data: options?.params?.before === "stopped1"
      ? { items: [{ ...archive, id: "stopped2" }], before: null }
      : { items: [{ ...archive, id: "stopped1" }], before: "stopped1" } };
    if (!path.endsWith("/versions")) return fallback(path, options);
    const id = path.split("/").at(-2);
    return { data: { plan_id: id, current: 1, review_id: "review", status: id === plan.id ? "RUNNING" : "STOPPED",
      versions: [1, 2].map(version => ({ ...plan, version, created_at: wallet.time, released: version === 1 })),
      diagnostics: id === "stopped2" ? [
        { at: wallet.time, lane: "shadow", status: "partial", reason: "SIGNAL", version: 2, release: "shadow-2",
          signal: "-1", side: "SELL", quantity: "0.2", cash_change: "0.123", fee: "0.003" },
      ] : [],
      published: false, shadow: null, changes: [], before: null, observations: id === "stopped2" ? [observation] : [] } };
  });
  api.post.mockResolvedValue({ data: { matched: true, bars: 20, digest: observation.digest, signal: observation.signal } });
  renderPage("/strategies?tab=versions");
  if (active) {
    expect(await screen.findByRole("button", { name: "新建版本" })).toBeEnabled();
    fireEvent.click(await screen.findByRole("button", { name: "已结束策略" }));
  }
  expect(await screen.findByText("没有可复算的历史信号。")).toBeVisible();
  expect(screen.getByLabelText("选择个人策略")).toHaveValue("stopped1");
  expect(screen.getByText("执行诊断 · 暂无执行记录")).toBeVisible();
  expect(screen.getByText("结束时版本")).toBeVisible();
  expect(screen.queryByRole("button", { name: /新建版本|影子运行|升级练习策略|回退练习策略/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "加载更多已结束策略" }));
  await screen.findByRole("option", { name: /stopped2/ });
  expect(api.get).toHaveBeenCalledWith(base + "archive", expect.objectContaining({ params: { before: "stopped1" } }));
  expect(screen.queryByRole("button", { name: "加载更多已结束策略" })).toBeNull();
  change(/选择个人策略/, "stopped2");
  const replay = await screen.findByRole("button", { name: "复算信号" });
  const toggle = screen.getByText("执行诊断");
  expect(toggle.closest("summary")).toHaveTextContent("影子运行 v2");
  fireEvent.click(toggle);
  expect(screen.getByText("影子现金变动")).toHaveTextContent("0.123 USDT");
  expect(screen.getByText("shadow-2")).toBeVisible();
  expect(screen.queryByRole("link", { name: /查看练习订单/ })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(replay);
  expect(await screen.findByText(/复算一致/)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(base + "stopped2/replay", { release: observation.release, bar_end: wallet.time });
});

it("keeps same-signal shadow and external deltas separate and never invents comparisons or delays", async () => {
  plans = [plan];
  const unavailable = { signal_seconds: null, shadow_gap_bps: null, shadow_quantity_gap: null };
  const observation = { version: 1, bar_end: wallet.time, digest: "digest", outcome: "filled", signal: "0.001",
    close: "50000", backtest_qty: "0.001", quantity: "0.001", quantity_gap: "0", price: "50000",
    slippage_bps: "0", fee: "0.05", live: [], quality: unavailable };
  const fallback = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (url: string) => {
    if (url.endsWith("/archive")) return { data: { items: [], before: null } };
    if (!url.endsWith("/versions")) return fallback(url);
    return { data: { plan_id: plan.id, current: 1, review_id: "review", status: "RUNNING", published: false,
      versions: [1, 2].map(version => ({ ...plan, version, created_at: wallet.time, released: version === 1 })),
      shadow: null, changes: [], before: null, observations: [
        { ...observation, release: "paper", shadow: false, live: [{
          request_id: "external-1", status: "filled", matched: true, quantity: "0.0005", price: "50005",
          slippage_bps: "1", quantity_gap: "-0.0005", delay_seconds: null, fees: {},
        }] },
        { ...observation, version: 2, release: "shadow", shadow: true, quantity: "0.0009", price: "49995",
          quality: { signal_seconds: 0, shadow_gap_bps: "-1", shadow_quantity_gap: "-0.0001" } },
        { ...observation, version: 2, release: "shadow", shadow: true, bar_end: wallet.time - 14400 },
      ] } };
  });
  renderPage("/strategies?tab=versions");
  const shadows = await screen.findAllByText("影子相对练习滑点");
  expect(shadows).toHaveLength(2);
  expect(shadows[0].nextElementSibling).toHaveTextContent("-1.0000 bp");
  expect(shadows[1].nextElementSibling).toHaveTextContent("—");
  expect(screen.getAllByText("影子量 − 练习量")[0].nextElementSibling).toHaveTextContent("-0.0001");
  expect(screen.getAllByText("收盘至首次决策")[1].nextElementSibling).toHaveTextContent("0 s");
  const summary = screen.getByText(/外部成交 · 全部成交/);
  fireEvent.click(summary);
  const external = within(summary.closest("details")!);
  expect(external.getByText("实盘量 − 练习量").nextElementSibling).toHaveTextContent("-0.0005");
  expect(external.getByText("相对练习滑点").nextElementSibling).toHaveTextContent("+1.0000 bp");
  expect(external.getByText("信号至提交用时").nextElementSibling).toHaveTextContent("—");
  expect(api.post).not.toHaveBeenCalled();
});

it("distinguishes demo, personal and community activity in alerts", () => {
  expect(messageTitle("COPY_SELL", translate.zh)).toBe("跟单卖出");
  expect(messageTitle("COPY_SELL", translate.zh, "trader")).toBe("社区跟单卖出");
  expect(messageTitle("COPY_BUY", translate.en, "strategy")).toBe("Strategy buy");
  expect(messageTitle("COPY_BUY", translate.ja, "strategy")).not.toBe("Strategy buy");
});

it("requires a successful replay of the exact settings before funding the plan", async () => {
  renderPage("/strategies");
  const start = await screen.findByRole("button", { name: "启动交易练习" });
  expect(start).toBeEnabled();
  expect(api.post).toHaveBeenCalledWith("/exchange/strategies/backtest", {
    symbol: btc.symbol, template: "sma_cross", params: { quantity: 0.001, fast: 10, slow: 30 }, budget: "1000",
  }, expect.anything());
  change(/快线周期/, "30");
  expect(screen.getByRole("alert")).toHaveTextContent("快线周期应小于慢线周期");
  expect(screen.getByRole("button", { name: "运行回测" })).toBeDisabled();
  change(/策略模板/, "dca");
  change(/每次买入/, "0.0005");
  expect(start).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "运行回测" }));
  const spec = { symbol: btc.symbol, template: "dca", params: { quantity: 0.0005, interval_bars: 6 }, budget: "1000" };
  const updated = await screen.findByRole("button", { name: "启动交易练习" });
  expect(api.post).toHaveBeenLastCalledWith("/exchange/strategies/backtest", spec, expect.anything());
  fireEvent.click(updated);
  fireEvent.click(screen.getByLabelText(/同步已有持仓/));
  change(/止损/, "5");
  fireEvent.click(screen.getByRole("button", { name: "启用并练习买入" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/strategies",
    { ...spec, stop_pct: "5", mirror: true, quoted_at: quotes.time, request_id: expect.any(String) }, expect.anything()));
});

it("keeps performance private when publishing without explicit consent", async () => {
  plans = [plan];
  renderPage("/strategies?tab=mine");
  fireEvent.click(await screen.findByRole("button", { name: "交易员入驻" }));
  expect(screen.getByLabelText(/公开练习绩效/)).not.toBeChecked();
  change(/公开别名/, "Alice");
  fireEvent.click(screen.getByRole("button", { name: "确认公开策略" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/strategies/abc/publish",
    { alias: "Alice", share_performance: false, request_id: expect.any(String) }, expect.anything()));
});

it("publishes by plan ID and requires confirmation when pausing a published strategy", async () => {
  plans = [plan];
  renderPage("/strategies?tab=mine");
  fireEvent.click(await screen.findByRole("button", { name: "交易员入驻" }));
  change(/公开别名/, "alice@example");
  fireEvent.click(screen.getByLabelText(/公开练习绩效/));
  expect(screen.getByRole("button", { name: "确认公开策略" })).toBeDisabled();
  change(/公开别名/, "Alice");
  plans = [{ ...plan, publication_id: "public-id", alias: "Alice" }];
  fireEvent.click(screen.getByRole("button", { name: "确认公开策略" }));
  await screen.findByText("撤下策略");
  expect(api.post).toHaveBeenCalledWith("/exchange/strategies/abc/publish",
    { alias: "Alice", share_performance: true, request_id: expect.any(String) }, expect.anything());
  const pause = screen.getByRole("button", { name: "暂停" });
  await waitFor(() => expect(pause).toBeEnabled());
  fireEvent.click(pause);
  expect(screen.getByRole("dialog")).toHaveTextContent("会让所有跟单计划退出");
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "确认暂停" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/copies/abc",
    { operation: "pause", request_id: expect.any(String) }, expect.anything()));
});

it("shows only other users' copy actions and requires a per-buy limit within the follower budget", async () => {
  renderPage("/copy-trading?tab=traders");
  expect(await screen.findByRole("link", { name: "管理我的策略" })).toHaveAttribute("href", "/strategies?tab=mine");
  expect(screen.getAllByRole("button", { name: "自动跟单" })).toHaveLength(1);
  change(/搜索别名/, "ali");
  expect(screen.queryByText("Mine")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "自动跟单" }));
  change(/跟单预算/, "300");
  change(/每笔上限/, "301");
  expect(screen.getByRole("button", { name: "启用自动跟单" })).toBeDisabled();
  change(/每笔上限/, "50");
  fireEvent.click(screen.getByLabelText(/同步已有持仓/));
  fireEvent.click(screen.getByRole("button", { name: "启用并练习买入" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/traders/abc/copy", {
    budget: "300", fixed: "50", mirror: true, quoted_at: quotes.time, request_id: expect.any(String),
  }, expect.anything()));
});
