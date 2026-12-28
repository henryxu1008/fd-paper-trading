import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider, useExchange } from "./data";
import { EntryDetail } from "./EntryDetail";
import { btc, quotes, wallet } from "./fixtures.testdata";
import type { CopyPlan, Portfolio } from "./types";
import { StrategyPortfolio } from "./StrategyPortfolio";
import { StrategyPerformance } from "./StrategyPerformance";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));

const base: CopyPlan = {
  id: "first", symbol: btc.symbol, leader: "private-one", origin: "strategy", status: "RUNNING",
  budget: "100", cash: "100", quantity: "0", avg_price: "0", mark: btc.price, equity: "100", pnl: "0",
  fees: "0", realized_pnl: "0", fills: 0, fresh: true, started_at: wallet.time, last_bar: wallet.time,
  release: "launch", version: 1, template: "dca", params: { quantity: 0.001, interval_bars: 1 },
};
const two: CopyPlan = { ...base, id: "second", symbol: "ETHUSDT", publication_id: "public", alias: "Public",
  release: "rollback" };
let current: Portfolio;
let cache: QueryClient;
const key = "fd-exchange-pending-v2:" + wallet.user.id;
const original = HTMLDialogElement.prototype.showModal;
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const portfolioRoute = "/exchange/strategies/portfolio";
const future = { v7_startTransition: true, v7_relativeSplatPath: true };

function Controls() {
  const { portfolio } = useExchange();
  return portfolio ? <StrategyPortfolio plans={portfolio.copies!} sequence={portfolio.sequence} /> : null;
}

function operate() {
  return render(<QueryClientProvider client={cache}><MemoryRouter future={future}>
    <ExchangeProvider><Controls /></ExchangeProvider>
  </MemoryRouter></QueryClientProvider>);
}

beforeEach(() => {
  localStorage.clear();
  useAuth.getState().setToken("local");
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  current = { ...wallet, sequence: 3, copies: [base, two] };
  api.get.mockImplementation(async (url: string) => ({ data: url.endsWith("/markets") ? quotes : current }));
});
afterEach(() => {
  cleanup();
  cache.clear();
  HTMLDialogElement.prototype.showModal = original;
  useAuth.getState().logout();
  vi.resetAllMocks();
  localStorage.clear();
});

it("sends only explicitly selected running plans and warns about follower exits", async () => {
  current.copies!.push({ ...base, id: "third", status: "PAUSED" }, { ...base, id: "last", status: "SELLING" });
  api.post.mockResolvedValue({ data: { id: two.id, event: "COPY_PAUSE", replayed: false } });
  operate();
  fireEvent.click(await screen.findByRole("button", { name: "批量暂停 (2)" }));
  const dialog = within(screen.getByRole("dialog"));
  const submit = dialog.getByRole("button", { name: "确认批量暂停" });
  expect(submit).toBeDisabled();
  expect(dialog.queryByText(/所有跟单计划退出/)).toBeNull();
  fireEvent.click(dialog.getByLabelText(/ETHUSDT/));
  expect(dialog.getByText(/所有跟单计划退出/)).toBeVisible();
  fireEvent.click(submit);
  fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(portfolioRoute, {
    request_id: expect.any(String), operation: "pause", expected_sequence: 3,
    plans: [{ id: two.id, release: two.release, last_bar: two.last_bar }],
  }, expect.any(Object));
});

it("reports only current failed executions and identifies every strategy in a committed receipt", async () => {
  const failure = { lane: "paper" as const, status: "waiting" as const, at: wallet.time, reason: "EXECUTION_RETRY" };
  current.copies = [{ ...base, diagnostics: [failure] },
    { ...two, diagnostics: [{ ...failure, status: "filled", reason: "SIGNAL" }, failure] }];
  render(<QueryClientProvider client={cache}><MemoryRouter future={future}><ExchangeProvider>
    <Controls />
    <EntryDetail onClose={vi.fn()} entry={{ sequence: 5, kind: "COPY_PAUSE", amount: "0", balance: "10",
      time: wallet.time, origin: "strategy", copy_id: two.id, portfolio_ids: [base.id, two.id],
      strategy_version: 2, strategy_release: two.release }} />
  </ExchangeProvider></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByRole("status")).toHaveTextContent("等待重新调度 (1)");
  const receipt = within(screen.getByRole("dialog"));
  expect(receipt.getByText("v2 · rollback")).toBeVisible();
  expect(receipt.getByRole("link", { name: "first" })).toHaveAttribute("href", "/strategies?tab=versions&plan=first");
});

it.each([{ release: "new-release" }, { last_bar: base.last_bar + 14400 }, { publication_id: "new" }])(
  "invalidates the review even without a ledger change when a strategy changes %o", async change => {
    operate();
    fireEvent.click(await screen.findByRole("button", { name: "批量暂停 (2)" }));
    fireEvent.click(screen.getByLabelText("全选可操作策略"));
    const submit = screen.getByRole("button", { name: "确认批量暂停" });
    expect(submit).toBeEnabled();
    current = { ...current, copies: [{ ...base, ...change }, two] };
    act(() => { cache.setQueryData(["exchange", "portfolio"], current); });
    expect(await screen.findByRole("alert")).toHaveTextContent("状态已变化");
    expect(submit).toBeDisabled();
    fireEvent.click(submit);
    expect(api.post).not.toHaveBeenCalled();
  });

it("reconciles a lost batch response after reload with one POST and only a receipt selector stored", async () => {
  current.copies = [base, two].map(p => ({ ...p, status: "PAUSED" as const }));
  api.post.mockRejectedValue(new Error("response lost"));
  const originalGet = api.get.getMockImplementation()!;
  const result = { id: two.id, event: "COPY_RESUME", replayed: true, sequence: 5 };
  let committed = false;
  api.get.mockImplementation(async (url: string) => url.includes("/commands/")
    ? { data: { owner_id: wallet.user.id, request_id: url.split("/").at(-1), result: committed ? result : null } }
    : originalGet(url));
  const first = operate();
  fireEvent.click(await screen.findByRole("button", { name: "批量恢复 (2)" }));
  fireEvent.click(screen.getByLabelText("全选可操作策略"));
  click("确认批量恢复");
  await screen.findByText(/暂未查到记录/);
  expect(screen.getByRole("button", { name: "批量恢复 (2)" })).toBeDisabled();
  expect(api.post.mock.calls[0][1].operation).toBe("resume");
  const { request_id } = api.post.mock.calls[0][1];
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual({ owner: wallet.user.id, kind: "strategy_portfolio", request_id });
  first.unmount();
  cache.clear();
  committed = true;
  current = { ...current, sequence: 5, copies: [base, two] };
  operate();
  await waitFor(() => expect(localStorage.getItem(key)).toBeNull());
  expect(api.get).toHaveBeenCalledWith("/exchange/commands/" + request_id, expect.any(Object));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "批量暂停 (2)" })).toBeEnabled();
});

const scope = { owner: wallet.user.id, planId: base.id, symbol: base.symbol };
const release = { version: 1, release: base.release, verified: true, fees: "0.081", fills: 1, realized_pnl: "-0.08" };
const fill = { ...release, sequence: 21, order_id: "copy-21", time: wallet.time, side: "SELL", price: "50000",
  quantity: "0.001", fee: "0.081", signal_at: null, source: "local_synthetic" };
const report = { plan_id: base.id, symbol: base.symbol, as_of: 21, before: 21,
  rows: [fill], releases: [release, { ...release, release: two.release }] };

function performance(props = scope) {
  return <QueryClientProvider client={cache}><MemoryRouter future={future}>
    <StrategyPerformance {...props} />
  </MemoryRouter></QueryClientProvider>;
}

it("pins totals to the original snapshot, distinguishes rollbacks and leaves incomplete evidence unknown", async () => {
  const unknown = { ...release, version: null, release: null, verified: false, fees: null, realized_pnl: null };
  api.get.mockResolvedValueOnce({ data: report }).mockResolvedValueOnce({ data: { ...report, releases: [unknown],
    rows: [{ ...fill, ...unknown, sequence: 7, order_id: "copy-7", fee: null }], before: null } });
  render(performance());
  expect(api.get).not.toHaveBeenCalled();
  click("查看收益归因");
  expect(await screen.findByRole("link", { name: /回查成交/ })).toHaveAttribute("href", "/orders?order_id=copy-21");
  expect(screen.getAllByText(base.release!)).toHaveLength(2);
  expect(screen.getByText(two.release!)).toBeVisible();
  expect(screen.getAllByText("v1")).toHaveLength(3);
  click("更早的成交");
  expect((await screen.findAllByText("版本依据不足"))).toHaveLength(2);
  expect(api.get).toHaveBeenLastCalledWith("/exchange/strategies/first/performance",
    expect.objectContaining({ params: { as_of: 21, before: 21 } }));
  expect(screen.queryByText("v1")).toBeNull();
  expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(4);
  expect(screen.getByRole("link", { name: /回查成交/ })).toHaveAttribute("href", "/orders?order_id=copy-7");
  expect(api.post).not.toHaveBeenCalled();
});

it("discards an inconsistent cursor, refreshes from the latest page, and never displays another plan", async () => {
  api.get.mockResolvedValueOnce({ data: report }).mockResolvedValueOnce({ data: { ...report, as_of: 22 } })
    .mockResolvedValueOnce({ data: report }).mockResolvedValueOnce({ data: report });
  const view = render(performance());
  click("查看收益归因");
  fireEvent.click(await screen.findByRole("button", { name: "更早的成交" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("无法核对");
  expect(screen.queryByRole("link")).toBeNull();
  click("刷新最新成交");
  await screen.findByRole("link");
  expect(api.get.mock.calls[2][1].params).toBeUndefined();
  view.rerender(performance({ ...scope, owner: "another", planId: two.id }));
  expect(screen.queryByRole("link")).toBeNull();
  expect(await screen.findByRole("alert")).toHaveTextContent("无法核对");
});

it("does not reuse an old owner's fills when an in-flight request completes late", async () => {
  let finish!: (response: unknown) => void;
  api.get.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce({ data: { ...report, rows: [], releases: [], as_of: 0, before: null } });
  const view = render(performance());
  click("查看收益归因");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  view.rerender(performance({ ...scope, owner: "another" }));
  await screen.findByText("这个策略尚无模拟成交。");
  await act(async () => finish({ data: report }));
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("这个策略尚无模拟成交。")).toBeVisible();
});
