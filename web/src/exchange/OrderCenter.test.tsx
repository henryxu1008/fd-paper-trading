import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import OrderCenter from "./OrderCenter";
import { lookup, path, rowKey, type CenterOrder, type Detail, type Page, type QualityReport } from "./orderCenterModel";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, portfolio: wallet }) }));

let row: CenterOrder;
let list: Page;
let response: Detail;
let cache: QueryClient;

beforeEach(() => {
  cache = new QueryClient();
  row = {
    reference: "65881748-dbd8-4212-9d7a-2d921acf53f0", origin: "demo", environment: "demo",
    venue: "binance", site: "global", account: null, current_account: null,
    source: "manual", product: "spot", symbol: "BTCUSDT", quote: "USDT", side: "BUY", quantity: "1", price: "50000",
    client_id: "example-client", venue_order_id: null, filled: "0", active: true, status: "unknown",
    busy: false, updated_at: 1800000000, attention: "unknown", recoverable: true,
  };
  list = { owner_id: wallet.user.id, before: null, items: [row], accounts: ["desk"] };
  response = { owner_id: wallet.user.id, order: row, events: [], fees: [], attributed: null };
  api.get.mockImplementation(async url => ({ data: structuredClone(url === path ? list : response) }));
});
afterEach(() => { cleanup(); cache.clear(); vi.useRealTimers(); vi.resetAllMocks(); });

function show() {
  render(<QueryClientProvider client={cache}><MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <OrderCenter />
  </MemoryRouter></QueryClientProvider>);
}

it("opens the exact local reference and restores mobile focus to the invoking row", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  try {
    Object.assign(row, { origin: "paper", environment: "paper", venue: null, status: "FILLED", attention: null,
      filled: "1", active: false, recoverable: false });
    list.items = [{ ...row, reference: "copy-3" }, row];
    show();
    const [first, target] = await screen.findAllByRole("button", { name: /查看该订单详情.*BTCUSDT/ });
    expect(first).not.toHaveAttribute("aria-pressed");
    expect(first).toHaveAttribute("aria-expanded", "false");
    target.focus();
    fireEvent.click(target);
    expect(target).toHaveAttribute("aria-expanded", "true");
    const back = screen.getByRole("button", { name: "返回订单列表" });
    expect(back).toHaveFocus();
    expect(await screen.findByRole("link", { name: "前往原订单页" })).toHaveAttribute("href",
      "/orders?symbol=BTCUSDT&order_id=" + row.reference);
    fireEvent.click(back);
    expect(target).toHaveFocus();
    expect(target).toHaveAttribute("aria-expanded", "false");
  } finally { vi.unstubAllGlobals(); }
});

const qualityUrl = path + "/quality";
function qualityFixture() {
  const unknown = { value: null, samples: 0 };
  const report: QualityReport = {
    owner_id: wallet.user.id, as_of: row.updated_at, limit: 200, truncated: true, groups: [{
      origin: "live", orders: 200, fill_pct: { value: "62.5000", samples: 197 }, ack_seconds: unknown,
      first_fill_seconds: { value: "0", samples: 21 }, cancel_seconds: { value: "1.5", samples: 2 },
      cancel_pct: { value: "50", samples: 4 }, cancel_attempts: 6, cancel_pending: 2, cancel_lost: 2,
      slippage: [
        { benchmark: "signal_close", bps: { value: "2.3", samples: 7 } },
        { benchmark: "paper_fill", bps: { value: "-0.25", samples: 5 } },
      ],
    }],
  };
  const fallback = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (url, options) => url === qualityUrl
    ? { data: structuredClone(report) } : fallback(url, options));
  return report;
}

it("keeps cross-page quality scoped to the applied filters, window and account, with separate benchmark samples", async () => {
  list.before = "1800000000.demo." + row.reference;
  const report = qualityFixture();
  const reads = () => api.get.mock.calls.filter(([url]) => url === qualityUrl);
  show();
  await screen.findByRole("option", { name: "desk" });
  fireEvent.change(screen.getByRole("combobox", { name: "外部账户" }), { target: { value: "desk" } });
  fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
  expect(reads()).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: /执行质量分析/ }));
  const group = within(await screen.findByRole("article", { name: "交易所实盘" }));
  expect(screen.getByText(/只统计最近更新的订单/)).toHaveTextContent("200");
  expect(group.getByText("成交比例").nextElementSibling).toHaveTextContent("62.5% n = 197");
  expect(group.getByText("下单确认用时").nextElementSibling).toHaveTextContent("— n = 0");
  expect(group.getByText("首笔成交用时").nextElementSibling).toHaveTextContent("0 s n = 21");
  expect(group.getByText("撤单成功率").nextElementSibling).toHaveTextContent("50% n = 4");
  expect(group.getByText(/成交滑点 · 信号收盘价/).nextElementSibling).toHaveTextContent("+2.3000 bp n = 7");
  expect(group.getByText(/成交滑点 · 来源练习单成交价/).nextElementSibling).toHaveTextContent("-0.2500 bp n = 5");
  expect(reads()[0][1].params).toEqual({ account: "desk", environment: "live" });
  expect(reads()[0][1].params).not.toHaveProperty("before");
  fireEvent.click(screen.getByRole("button", { name: "上一页" }));
  await screen.findByRole("button", { name: "下一页" });
  expect(reads()).toHaveLength(1);
  report.groups = [];
  report.truncated = false;
  fireEvent.change(screen.getByLabelText("订单更新时间"), { target: { value: "7" } });
  expect(await screen.findByText("所选时段内没有匹配的订单")).toBeVisible();
  expect(screen.queryByText("62.5%")).toBeNull();
  fireEvent.change(screen.getByLabelText("交易对代码"), { target: { value: "ethusdt" } });
  expect(reads()).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "筛选订单" }));
  await waitFor(() => expect(reads().at(-1)?.[1].params).toEqual({
    environment: "live", account: "desk", symbol: "ETHUSDT", window_days: 7,
  }));
  expect(api.post).not.toHaveBeenCalled();
});

it("hides report data from another owner and revalidates it with the list on refresh", async () => {
  const report = qualityFixture();
  report.owner_id = "other-owner";
  show();
  fireEvent.click(await screen.findByRole("button", { name: /执行质量分析/ }));
  await screen.findByRole("button", { name: /连接失败/ });
  expect(screen.queryByText("62.5%")).toBeNull();
  report.owner_id = wallet.user.id;
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  expect(await screen.findByText("62.5%")).toBeVisible();
  report.owner_id = "other-owner";
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByRole("button", { name: /连接失败/ });
  expect(screen.queryByText("62.5%")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("shows a partial order's price evidence in its own quote asset, including unknown versus measured zero delays", async () => {
  Object.assign(row, { quote: "JPY", filled: "0.25", status: "canceled", active: false, recoverable: false, attention: null });
  response.quality = {
    benchmark: "paper_fill", benchmark_price: "50000", average_price: "49999.75", slippage_bps: "-0.05",
    fill_pct: "25", signal_seconds: null, ack_seconds: 0, first_fill_seconds: 13,
    cancel_outcome: "canceled", cancel_seconds: null,
  };
  show();
  const title = await screen.findByText("单笔执行质量");
  expect(title.closest("summary")).toHaveTextContent("成交比例 25%");
  expect(title.closest("summary")).toHaveTextContent("成交滑点 -0.0500 bp");
  fireEvent.click(title);
  const metrics = within(title.closest("details")!);
  expect(metrics.getByText("成交均价").nextElementSibling).toHaveTextContent("49999.75 JPY");
  expect(metrics.getByText("来源练习单成交价").nextElementSibling).toHaveTextContent("50000 JPY");
  expect(metrics.getByText("撤单成功")).toBeVisible();
  expect(metrics.getByText("下单确认用时").nextElementSibling).toHaveTextContent("0 s");
  expect(metrics.getByText("撤单确认用时").nextElementSibling).toHaveTextContent("—");
  expect(metrics.getByText("首笔成交用时").nextElementSibling).toHaveTextContent("13 s");
  expect(api.post).not.toHaveBeenCalled();
});

it("distinguishes an initial risk check and local intent from missing execution and accounting evidence", async () => {
  Object.assign(row, { origin: "live", environment: "live", account: "desk", current_account: "desk" });
  response.diagnostics = { reason: "unknown", next: "verify_order", source_order: "copy-52", plan_id: "grant-2",
    risks: [], steps: [
      { stage: "risk", state: "recorded", at: row.updated_at, reference: null },
      { stage: "submission", state: "recorded", at: row.updated_at, reference: row.reference },
      { stage: "receipt", state: "waiting", at: null, reference: null },
      { stage: "ledger", state: "missing", at: null, reference: null },
    ] };
  show();
  const toggle = await screen.findByText("执行诊断");
  expect(screen.getByText(/核验原单，避免重复委托/)).toBeVisible();
  fireEvent.click(toggle);
  const trace = within(toggle.closest("details")!);
  expect(trace.getByText(/预留额度时已通过初审/)).toBeVisible();
  expect(trace.getByText(/grant-2/)).toBeVisible();
  expect(trace.getByRole("link", { name: /来源练习单/ })).toHaveAttribute("href", "/order-center?environment=paper&q=copy-52");
  expect(trace.getAllByRole("listitem").map(item => item.dataset.state)).toEqual(["recorded", "recorded", "waiting", "missing"]);
  expect(trace.getByText("无记录")).toBeVisible();
  expect(trace.getByText("等待中")).toBeVisible();
  expect(trace.queryAllByText(/ UTC$/)).toHaveLength(2);
  expect(api.post).not.toHaveBeenCalled();
});

it.each([
  ["risk", "组合风控未通过", "review_risk"],
  ["statement_mismatch", "账单仍有未解决的差异", "reconcile"],
  ["unknown_transport_message", "原因未记录", "reconcile"],
] as const)("explains a %s block without exposing backend messages or rerouting to a venue", async (reason, message, next) => {
  Object.assign(row, { origin: "live", environment: "live", active: false, status: "rejected", attention: "rejected" });
  response.diagnostics = { reason, next, risks: reason === "risk" ? ["recovery", "circuit", "auto"] : [],
    source_order: "../wrong", plan_id: null, steps: [
      { stage: "submission", state: "blocked", at: row.updated_at, reference: row.reference },
    ] };
  show();
  const toggle = await screen.findByText("执行诊断");
  expect(toggle.closest("summary")).toHaveTextContent(message);
  if (reason === "risk") expect(toggle.closest("summary")).toHaveTextContent("还原核验未完成 · 组合已熔断 · 自动计划每日共享额度");
  fireEvent.click(toggle);
  expect(screen.queryByText(/unknown_transport_message/)).toBeNull();
  expect(screen.queryByRole("link", { name: /来源练习单/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "核验原单" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("recovers a demo original only on explicit request, with no new ticket or credentials", async () => {
  show();
  const button = await screen.findByRole("button", { name: "核验原单" });
  expect(api.get).toHaveBeenCalledWith(path + "/" + rowKey(row), expect.anything());
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockImplementation(async () => {
    Object.assign(row, { status: "filled", attention: null, active: false, recoverable: false, filled: "1" });
    return { data: row };
  });
  fireEvent.click(button);
  await waitFor(() => expect(screen.queryByRole("button", { name: "核验原单" })).toBeNull());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/exchange/connections/binance/orders/" + row.reference + "/refresh",
    {}, expect.anything());
  expect(screen.getByRole("link", { name: "前往原订单页" })).toHaveAttribute("href", "/connections?venue=binance");
});

it("does not reopen a demo receipt after a delayed lookup when the user switched to paper", async () => {
  let finish!: () => void;
  const lookupDone = new Promise<void>(resolve => { finish = resolve; });
  api.post.mockReturnValue(lookupDone);
  show();
  fireEvent.click(await screen.findByRole("button", { name: "核验原单" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  list.items = [];
  fireEvent.change(screen.getByRole("combobox", { name: "执行环境" }), { target: { value: "paper" } });
  expect(await screen.findByText("没有符合条件的订单")).toBeVisible();
  await act(async () => { finish(); await lookupDone; });
  await waitFor(() => expect(cache.isFetching()).toBe(0));
  expect(screen.getByRole("combobox", { name: "执行环境" })).toHaveValue("paper");
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("uses the current alias for a verified live binding and displays signed fees by currency", async () => {
  Object.assign(row, { origin: "live", environment: "live", account: "previous", current_account: "desk" });
  response.fees = [{ asset: "BTC", amount: "-0.0001" }, { asset: "USDT", amount: "0.004" }];
  response.attributed = "0.5";
  response.opening_unitemized = "0.125";
  show();
  const button = await screen.findByRole("button", { name: "核验原单" });
  expect(screen.getByText("期初已成交（无逐笔明细）")).toBeVisible();
  expect(screen.getByText("0.125")).toBeVisible();
  expect(screen.getByText("-0.0001 BTC")).toBeVisible();
  expect(screen.getByText("0.004 USDT")).toBeVisible();
  expect(screen.getByRole("link", { name: "前往原订单页" })).toHaveAttribute("href", "/venues?tab=orders&account=desk");
  api.post.mockRejectedValue(new Error("never render transport messages"));
  fireEvent.click(button);
  expect(await screen.findByRole("alert")).not.toHaveTextContent("transport");
  expect(api.post).toHaveBeenCalledWith("/exchange/venues/desk/orders/" + row.reference + "/refresh", {}, expect.anything());
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("cannot route an imported, terminal, unbound or mixed-environment record", () => {
  expect(lookup({ ...row, origin: "imported" })).toBeNull();
  expect(lookup({ ...row, active: false })).toBeNull();
  expect(lookup({ ...row, recoverable: false })).toBeNull();
  expect(lookup({ ...row, environment: "live", current_account: "desk" })).toBeNull();
  expect(lookup({ ...row, environment: "live", origin: "live", current_account: "../wrong" })).toBeNull();
});

it("drops a mismatched detail response even if it shares the same request ID", async () => {
  response.order = { ...row, origin: "live", environment: "live", account: "hidden" };
  show();
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText(/hidden/)).toBeNull();
  expect(screen.queryByRole("button", { name: "核验原单" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("resets the page cursor on filter changes, uses exact ID search and never queries an exchange", async () => {
  list.before = "1800000000.demo." + row.reference;
  show();
  fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(path, expect.objectContaining({
    params: expect.objectContaining({ before: list.before }),
  })));
  fireEvent.change(screen.getByLabelText("交易对代码"), { target: { value: "ethusdt" } });
  fireEvent.change(screen.getByLabelText(/请求号、/), { target: { value: "12345" } });
  fireEvent.click(screen.getByRole("button", { name: "筛选订单" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(path, expect.objectContaining({
    params: expect.objectContaining({ symbol: "ETHUSDT", q: "12345", before: undefined }),
  })));
  const select = screen.getByRole("combobox", { name: "外部账户" });
  expect(within(select).getByText("desk")).toBeInTheDocument();
  fireEvent.change(select, { target: { value: "desk" } });
  expect(screen.getByRole("combobox", { name: "执行环境" })).toHaveValue("live");
  expect(api.post).not.toHaveBeenCalled();
});

it.each([false, true])("reconciles a busy receipt once on page two, attention filter %s", async filtered => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const other = ["exchange", "portfolio", "order-center", "other", {}];
  cache.setQueryData(other, { owner_id: "other" });
  row.busy = true;
  list.before = "1800000000.demo." + row.reference;
  show();
  await screen.findByText("正在核验中");
  if (filtered) {
    fireEvent.click(screen.getByRole("button", { name: "需要核对" }));
    await screen.findByText("正在核验中");
  }
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await screen.findByText("正在核验中");
  const reads = () => api.get.mock.calls.filter(([url]) => url === path);
  const initial = reads().length;
  const selected = screen.getByRole("button", { name: /BTCUSDT/ });
  fireEvent.click(selected);
  expect(selected).toHaveTextContent("0 / 1");
  Object.assign(row, { busy: false, status: "filled", filled: "1", active: false, recoverable: false, attention: null });
  if (filtered) list.items = [];
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  const receipt = screen.getByRole("complementary");
  await within(receipt).findByText("全部成交");
  expect(within(receipt).getByText("1 / 1")).toBeVisible();
  if (filtered) {
    expect(await screen.findByText("没有符合条件的订单")).toBeVisible();
    expect(screen.queryByRole("button", { name: /BTCUSDT/ })).toBeNull();
  } else {
    await waitFor(() => expect(selected).toHaveTextContent("全部成交"));
    expect(selected).toHaveTextContent("1 / 1");
    expect(selected).toHaveAttribute("aria-expanded", "true");
  }
  expect(receipt).toBeVisible();
  expect(screen.getByRole("button", { name: "上一页" })).toBeEnabled();
  expect(reads().at(-1)?.[1].params).toMatchObject({ before: list.before, ...(filtered ? { view: "attention" } : {}) });
  expect(reads()).toHaveLength(initial + 1);
  expect(cache.getQueryState(other)?.isInvalidated).toBe(false);
  const count = api.get.mock.calls.length;
  await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
  expect(api.get).toHaveBeenCalledTimes(count);
  expect(api.post).not.toHaveBeenCalled();
});

it("refreshes a stale list on the first detail even if only the cumulative fill changed", async () => {
  response.order = { ...row, filled: "0.4" };
  const initial = structuredClone(list);
  list.items = [response.order];
  api.get.mockResolvedValueOnce({ data: initial });
  show();
  const selected = await screen.findByRole("button", { name: /BTCUSDT/ });
  await waitFor(() => expect(selected).toHaveTextContent("0.4 / 1"));
  expect(selected).toHaveAttribute("aria-expanded", "true");
  expect(api.get).toHaveBeenCalledTimes(3);
  expect(api.post).not.toHaveBeenCalled();
});

it.each([["USDJPY", "JPY"], ["XAUUSD", "USD"], ["BTCUSDT", "USDT"]])(
  "renders %s order and execution prices in %s and fees in the charged asset", async (symbol, quote) => {
    Object.assign(row, { origin: "paper", environment: "paper", venue: null, site: null, price: "150", symbol, quote,
      status: "CANCELLED", attention: "liquidated", active: false, recoverable: false });
    response.events = [{ operation: "ledger", at: row.updated_at, quantity: "1", price: "149.5",
      fee: "0.01", fee_asset: "USDT", levels: [{ quantity: "0.5", price: "149" }, { quantity: "0.5", price: "150" }] }];
    show();
    const detail = within(await screen.findByRole("complementary"));
    expect(await detail.findByText("150 " + quote)).toBeVisible();
    expect(detail.getByText("1 × 149.5 " + quote)).toBeVisible();
    fireEvent.click(detail.getByText(/逐笔成交/));
    expect(detail.getByText("0.5 × 149 " + quote)).toBeVisible();
    expect(detail.getByText("0.5 × 150 " + quote)).toBeVisible();
    expect(detail.getByText(/0\.01 USDT/)).toBeVisible();
    expect(detail.getByText("已触发强平")).toBeVisible();
    expect(screen.getByRole("button", { name: new RegExp(symbol) })).toHaveTextContent("已触发强平");
  },
);
