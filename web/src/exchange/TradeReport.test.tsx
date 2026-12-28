import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createPath, MemoryRouter, NavigationType, Route, Router, Routes, type To, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import Orders from "./Orders";
import Review from "./Review";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
const chart = vi.hoisted(() => ({ line: vi.fn(), bars: vi.fn(), remove: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" }, CrosshairMode: { Normal: 0 },
  createChart: () => ({
    addAreaSeries: () => ({ setData: chart.line }),
    addHistogramSeries: () => ({ setData: chart.bars, priceScale: () => ({ applyOptions: vi.fn() }) }),
    subscribeCrosshairMove: vi.fn(), timeScale: () => ({ fitContent: vi.fn() }), remove: chart.remove,
  }),
}));

const day = 86400;
const showModal = HTMLDialogElement.prototype.showModal;
const today = Math.floor(wallet.time / day) * day;
const order = {
  id: "parent", sequence: 10, created_at: today, symbol: btc.symbol, product: "spot", side: "BUY",
  status: "PARTIAL", source: "manual", quantity: "0.06", filled: "0.02", remaining: "0.04",
  price: "49000", fee: "0.98", realized_pnl: null, entries: [{ kind: "BUY", id: "child", sequence: 11, time: today, amount: "-980.98" }],
};
const totals = { realized_pnl: "-3.4", fees: "0.5", fills: 4, closed: 3, wins: 1, losses: 2 };
const report = {
  summary: { ...totals, win_rate: "33.333333", max_drawdown: "0.064" },
  start: today - day, end: today + day, reset_at: today - day + 15,
  daily: [
    { time: today - day, fills: 2, closed: 1, wins: 1, losses: 0, fees: "0.2", realized_pnl: "3", cumulative_pnl: "3" },
    { time: today, fills: 2, closed: 2, wins: 0, losses: 2, fees: "0.3", realized_pnl: "-6.4", cumulative_pnl: "-3.4" },
  ],
};
let cache: QueryClient;
function LoginRedirect() {
  return <p>{useLocation().state.from}</p>;
}
function renderPage(path: string) {
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        <Routes>
          <Route path="/orders" element={<Orders />} />
          <Route path="/review" element={<Review />} />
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
  api.get.mockImplementation(async (path: string, { params }) => {
    if (path.endsWith(".csv")) throw new Error("offline");
    if (path.endsWith("/markets")) return { data: quotes };
    if (path.endsWith("/portfolio")) return { data: wallet };
    if (path.endsWith("/review")) return { data: report };
    if (params.order_id) return { data: { items: [{ ...order, id: "copy-5", sequence: 5 }], before: null } };
    return { data: params.before ? { items: [], before: null } : { items: [order], before: 10 } };
  });
  api.post.mockResolvedValue({ data: { event: "CANCEL", id: order.id, replayed: false } });
});
afterEach(() => {
  HTMLDialogElement.prototype.showModal = showModal;
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it.each(["/orders?status=PARTIAL", "/review?source=copy"])("protects %s and preserves the original filters", async path => {
  useAuth.getState().logout();
  renderPage(path);
  expect(await screen.findByText(path)).toBeVisible();
  expect(api.get.mock.calls.every(([url]) => url.endsWith("/markets"))).toBe(true);
});

it("keeps a newer product edit when a slower source transition commits between rapid filter changes", async () => {
  const navigator = { createHref: (to: To) => typeof to === "string" ? to : createPath(to),
    push: vi.fn(), replace: vi.fn(), go: vi.fn() };
  const page = (search: string, navigationType = NavigationType.Replace) => <QueryClientProvider client={cache}>
    <Router location={"/orders" + search} navigator={navigator} navigationType={navigationType}>
      <ExchangeProvider><Orders /></ExchangeProvider>
    </Router>
  </QueryClientProvider>;
  const view = render(page(""));
  const choose = (name: string, value: string) =>
    fireEvent.change(screen.getByRole("combobox", { name }), { target: { value } });
  await screen.findByRole("combobox", { name: "订单来源" });
  choose("订单来源", "manual");
  choose("交易产品", "futures");
  view.rerender(page("?source=manual"));
  choose("订单状态", "CLOSED");
  const last = navigator.replace.mock.calls.at(-1)![0].search;
  expect(last).toBe("?source=manual&product=futures&status=CLOSED");
  view.rerender(page(last));
  expect(screen.getByRole("link", { name: "交易复盘" })).toHaveAttribute("href", "/review?source=manual&product=futures");
  choose("订单来源", "strategy");
  view.rerender(page("?symbol=BTCUSDT", NavigationType.Pop));
  choose("订单状态", "FILLED");
  expect(navigator.replace.mock.calls.at(-1)![0].search).toBe("?symbol=BTCUSDT&status=FILLED");
});

it("opens an off-page order by exact id without replacing the original filters or export", async () => {
  renderPage("/orders?symbol=BTCUSDT&order_id=copy-5");
  expect(await screen.findByText("copy-5")).toBeVisible();
  const detail = screen.getByRole("dialog");
  expect(api.get).toHaveBeenCalledWith("/exchange/orders", expect.objectContaining({ params: { order_id: "copy-5" } }));
  fireEvent(detail, new Event("close"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByRole("link", { name: "统一订单" })).toHaveAttribute("href", "/order-center?symbol=BTCUSDT");
  fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/exchange/orders.csv", expect.objectContaining({
    params: { symbol: "BTCUSDT" }, responseType: "blob",
  })));
});

const parentId = "1234abcd-2222-4333-8444-555555555555";
const childId = "5678abcd-2222-4333-8444-555555555555";

it.each([childId, parentId.toUpperCase()])("opens the canonical parent and live plan for %s", async reference => {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string, options) => {
    if (path.endsWith("/portfolio")) return { data: { ...wallet, active: [
      { id: parentId, plan: { time_in_force: "GTC", twap_slices: 5, released_slices: 3, twap_interval: 60 } },
    ] } };
    if (options.params?.order_id === reference) return { data: {
      items: [{ ...order, id: parentId, entries: [{ ...order.entries[0], id: childId }] }], before: null,
    } };
    return get(path, options);
  });
  renderPage("/orders?order_id=" + reference);
  expect(await screen.findByText(parentId)).toBeVisible();
  expect(within(screen.getByRole("dialog")).getByText("3 / 5")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});

it.each([0, 2])("does not open an unrelated order for %i exact results", async count => {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string, options) => options.params?.order_id === childId
    ? { data: { items: [order, { ...order, id: parentId }].slice(0, count), before: null } }
    : get(path, options));
  renderPage("/orders?order_id=" + childId);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法打开这笔订单");
  expect(screen.queryByText(parentId)).toBeNull();
});

it("exports the full filtered range, clears the cursor on filter change and cancels the parent of a partial fill", async () => {
  renderPage("/orders?symbol=BTCUSDT&start=2026-12-03&end=2026-12-03&source=manual");
  const params = { symbol: "BTCUSDT", source: "manual", start: Date.UTC(2026, 11, 3) / 1000, end: Date.UTC(2026, 11, 4) / 1000 };
  fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
  expect(await screen.findByText("暂无记录")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/exchange/orders", expect.objectContaining({ params: { ...params, before: 10 } }));
  fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("导出失败");
  expect(api.get).toHaveBeenCalledWith("/exchange/orders.csv", expect.objectContaining({ params, responseType: "blob" }));
  fireEvent.change(screen.getByRole("combobox", { name: "订单状态" }), { target: { value: "PARTIAL" } });
  fireEvent.click(await screen.findByRole("button", { name: "撤单" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/exchange/orders", expect.objectContaining({ params: { ...params, status: "PARTIAL" } }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/orders/parent/cancel",
    { request_id: expect.any(String) }, expect.anything()));
});

it("keeps partial IOC fills visible without exposing a cancel action on the discarded remainder", async () => {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation((path: string, params: unknown) => path.endsWith("/orders")
    ? Promise.resolve({ data: { items: [{ ...order, plan: { time_in_force: "IOC" } }] } })
    : get(path, params));
  renderPage("/orders");
  const table = await screen.findByRole("table");
  expect(table).toHaveTextContent("部分成交");
  expect(table).toHaveTextContent("IOC");
  expect(within(table).queryByRole("button", { name: "撤单" })).toBeNull();
});

it("applies queue updates from the same account sequence to the order center", async () => {
  renderPage("/orders");
  const table = await screen.findByRole("table");
  cache.setQueryData(["exchange", "portfolio"], { ...wallet,
    active: [{ id: order.id, plan: { time_in_force: "GTC", post_only: true, queue: true, queue_ahead: "0.032" } }] });
  await waitFor(() => expect(table).toHaveTextContent("前方排队量 0.032"));
  expect(table).toHaveTextContent("Post Only");
  expect(api.get.mock.calls.filter(([path]) => path.endsWith("/orders"))).toHaveLength(1);
});

it("keeps historical slice progress and delayed booking time without advertising a cancelled release", async () => {
  const get = api.get.getMockImplementation()!;
  const plan = { time_in_force: "GTC", twap_slices: 5, twap_interval: 30, released_slices: 2, next_at: today + 60 };
  const event = { kind: "CANCEL", sequence: 12, plan, time: today + 35, booked_at: today + 48, amount: "2", balance: "650" };
  api.get.mockImplementation((path: string, params: unknown) => path.endsWith("/orders")
    ? Promise.resolve({ data: { items: [{ ...order, status: "CANCELLED", plan, entries: [event] }] } })
    : get(path, params));
  renderPage("/orders");
  const table = await screen.findByRole("table");
  expect(table).toHaveTextContent("2/5");
  fireEvent.click(within(table).getByRole("button", { name: "详情" }));
  expect(screen.getByText("2 / 5")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /#12/ }));
  expect(screen.getByText("入账时间 (UTC)")).toBeVisible();
  expect(screen.getByText(/00:00:48/)).toBeVisible();
  expect(screen.queryByText(/下次释放/)).toBeNull();
});

it("rejects invalid dates before fetching or exporting, then restores the UTC 30-day range", async () => {
  renderPage("/review?start=2020-01-01&end=2026-12-03");
  expect(await screen.findByRole("alert")).toHaveTextContent("366");
  fireEvent.change(screen.getByLabelText("开始日期 (UTC)"), { target: { value: "2026-12-04" } });
  expect(screen.getByRole("alert")).toHaveTextContent("有效的日期");
  expect(screen.queryByRole("button", { name: "导出 CSV" })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url.endsWith("/review"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "重置筛选" }));
  expect(await screen.findByText("33.33%")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/exchange/review", expect.objectContaining({
    params: { start: today - 29 * day, end: today + day },
  }));
});

it("renders daily results newest first, plots cumulative and daily series chronologically and updates on a new ledger event", async () => {
  renderPage("/review?symbol=BTCUSDT");
  const table = await screen.findByRole("table");
  expect(screen.getByText("0.064%")).toBeVisible();
  expect(within(table).getAllByRole("row")[1]).toHaveTextContent("-6.4-3.4");
  expect(chart.line).toHaveBeenCalledWith([{ time: today - day, value: 3 }, { time: today, value: -3.4 }]);
  expect(chart.bars).toHaveBeenCalledWith([
    expect.objectContaining({ time: today - day, value: 3 }), expect.objectContaining({ time: today, value: -6.4 }),
  ]);
  cache.setQueryData(["exchange", "portfolio"], { ...wallet, sequence: 99 });
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.endsWith("/review"))).toHaveLength(2));
  expect(chart.remove).toHaveBeenCalled();
});

it("explains why an incomplete settlement cannot produce a review or CSV", async () => {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string, config) => {
    if (path.includes("/review")) throw { isAxiosError: true, response: {
      status: 409, data: { error: { code: "evidence_gap" } },
    } };
    return get(path, config);
  });
  renderPage("/review");
  expect(await screen.findByText(/部分平仓缺少可靠/)).toBeVisible();
  expect(chart.line).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }));
  await waitFor(() => expect(screen.getAllByText(/部分平仓缺少可靠/)).toHaveLength(2));
});

it("leaves missing fees unknown without suppressing fees for complete days", async () => {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string, config) => path.endsWith("/review") ? {
    data: {
      ...report, summary: { ...report.summary, fees: null },
      daily: [report.daily[0], { ...report.daily[1], fees: null }],
    },
  } : get(path, config));
  renderPage("/review");
  expect(await screen.findByText(/部分成交缺少手续费记录/)).toBeVisible();
  expect(screen.getByText("手续费 · USDT").nextElementSibling).toHaveTextContent("—");
  const rows = within(screen.getByRole("table")).getAllByRole("row");
  expect(within(rows[1]).getAllByRole("cell")[4]).toHaveTextContent("—");
  expect(within(rows[2]).getAllByRole("cell")[4]).toHaveTextContent("0.2");
});
