import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider, useExchange } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { QuickPriceAlert } from "./QuickPriceAlert";
import type { PriceAlert } from "./priceAlertDraft";
import type { Market, Portfolio } from "./types";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const endpoint = "/exchange/alerts";
const initial: PriceAlert = { id: "first", symbol: btc.symbol, direction: "above", target: "50500", created_at: quotes.time };
const another: PriceAlert = { ...initial, id: "next", direction: "below", target: "49000" };
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const field = (name = "目标价") => screen.getByRole("textbox", { name });
let cache: QueryClient;
let active: PriceAlert[];
let account: Portfolio;

function Quick({ market }: { market: Market }) {
  const { portfolio } = useExchange();
  return portfolio && <QuickPriceAlert market={market} owner={portfolio.user.id} />;
}

const tree = (market: Market) => <QueryClientProvider client={cache}>
  <MemoryRouter initialEntries={["/quick"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ExchangeProvider><Quick market={market} /></ExchangeProvider>
  </MemoryRouter>
</QueryClientProvider>;
async function open(market = btc) {
  const view = render(tree(market));
  fireEvent.click(await screen.findByRole("button", { name: "价格提醒" }));
  await waitFor(() => expect(button("刷新提醒")).toBeEnabled());
  return view;
}

beforeEach(() => {
  vi.stubGlobal("WebSocket", undefined);
  useAuth.getState().setToken("local-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  active = [];
  account = { ...wallet, inbox: { unread: 0, latest_id: 0, alerts: 0 } };
  api.get.mockImplementation(async (path: string) => {
    if (path === "/exchange/markets") return { data: quotes };
    if (path === "/exchange/portfolio") return { data: account };
    if (path === endpoint) return { data: active };
    throw new Error("Unexpected path");
  });
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("rounds both sides away from the edit price and never silently reprices a target", async () => {
  const market = { ...btc, price: "0.1234", precision: 4 };
  const { rerender } = await open(market);
  fireEvent.change(field("涨跌幅"), { target: { value: "0.5" } });
  expect(field()).toHaveValue("0.1241");
  expect(button("跌至")).toHaveTextContent("0.1227");
  rerender(tree({ ...market, price: "0.1242" }));
  expect(field()).toHaveValue("0.1241");
  expect(screen.getByText("计算基准价 0.1234 USDT")).toBeVisible();
  expect(button("创建提醒")).toBeDisabled();
  fireEvent.click(button("跌至"));
  expect(field()).toHaveValue("0.1227");
  expect(button("创建提醒")).toBeEnabled();
  rerender(tree({ ...market, quality: "stale" }));
  expect(button("创建提醒")).toBeDisabled();
  expect(button("−3%")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("blocks repeated confirmations even across collapse and only deletes the selected market's alert", async () => {
  let finish!: () => void;
  active = [{ ...another, symbol: "ETHUSDT" }];
  api.post.mockImplementation(async () => {
    await new Promise<void>(resolve => { finish = resolve; });
    active = [...active, initial];
  });
  api.delete.mockImplementation(async () => { active = active.slice(0, 1); });
  await open();
  expect(screen.queryByText(/ETH/)).toBeNull();
  expect(screen.getByRole("link", { name: "全部提醒" })).toHaveAttribute("href", "/messages?symbol=BTCUSDT");
  fireEvent.click(button("+1%"));
  const form = field().closest("form")!;
  act(() => { fireEvent.submit(form); fireEvent.submit(form); });
  await waitFor(() => expect(finish).toBeDefined());
  fireEvent.click(button("价格提醒"));
  fireEvent.click(button("价格提醒"));
  await screen.findByText("暂无价格提醒");
  expect(button("+1%")).toBeDisabled();
  finish();
  await screen.findByText("≥ 50,500.00");
  await waitFor(() => expect(button("+1%")).toBeEnabled());
  fireEvent.click(button("+1%"));
  expect(button("创建提醒")).toBeDisabled();
  expect(screen.getByText("该价格提醒已存在。")).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(endpoint, {
    symbol: btc.symbol, target: "50500.00", direction: "above",
  }, expect.anything());
  fireEvent.click(button(/删除提醒 BTC/));
  await screen.findByText("暂无价格提醒");
  expect(api.delete).toHaveBeenCalledWith(endpoint + "/first", expect.anything());
  expect(active.map(a => a.symbol)).toEqual(["ETHUSDT"]);
});

it("requires a read after a timeout and never replays a write on reconnect", async () => {
  api.post.mockRejectedValueOnce(new Error("Response lost"));
  await open();
  fireEvent.click(button("+1%"));
  fireEvent.click(button("创建提醒"));
  await screen.findByText("无法确认操作结果，请先刷新提醒并核对消息。");
  expect(button("创建提醒")).toBeDisabled();
  fireEvent(window, new Event("offline"));
  active = [initial];
  fireEvent(window, new Event("online"));
  await screen.findByText("≥ 50,500.00");
  fireEvent.click(button("刷新提醒"));
  await waitFor(() => expect(screen.queryByText(/无法确认操作结果/)).toBeNull());
  expect(button("创建提醒")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("keeps the same alert row visible but locked while a changed account count refreshes", async () => {
  active = [initial];
  account.inbox!.alerts = 1;
  await open();
  const rowButton = button(/删除提醒 BTC/);
  let finish!: () => void;
  api.get.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { finish = resolve; });
    return { data: [initial, another] };
  });
  account = { ...account, inbox: { ...account.inbox!, alerts: 2 } };
  cache.setQueryData(["exchange", "portfolio"], account);
  await waitFor(() => expect(finish).toBeDefined());
  expect(button(/删除提醒 BTC/)).toBe(rowButton);
  expect(rowButton).toBeDisabled();
  await act(async () => finish());
  await screen.findByText("≤ 49,000.00");
  expect(rowButton).toBeEnabled();
});

it("discards a late pre-suspension list when another device replaces an alert without changing the count", async () => {
  active = [initial];
  account.inbox!.alerts = 1;
  await open();
  await screen.findByText("≥ 50,500.00");
  let finish!: () => void;
  api.get.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { finish = resolve; });
    return { data: [initial] };
  });
  fireEvent.click(button("刷新提醒"));
  await waitFor(() => expect(finish).toBeDefined());
  fireEvent(window, new Event("pagehide"));
  active = [another];
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  await screen.findByText("≤ 49,000.00");
  await act(async () => finish());
  expect(screen.queryByText("≥ 50,500.00")).toBeNull();
  expect(button(/删除提醒 BTC.*49,000/)).toBeEnabled();
});

it("polls same-count edits in the foreground without fetching the list for each market tick", async () => {
  vi.useFakeTimers();
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const reads = () => api.get.mock.calls.filter(([path]) => path === endpoint).length;
  active = [initial];
  account.inbox!.alerts = 1;
  render(tree(btc));
  await advance(10);
  expect(reads()).toBe(0);
  fireEvent.click(button("价格提醒"));
  await advance(10);
  expect(screen.getByText("≥ 50,500.00")).toBeVisible();
  active = [another];
  await advance(14_000);
  expect(reads()).toBe(1);
  await advance(1_000);
  expect(reads()).toBe(2);
  expect(screen.getByText("≤ 49,000.00")).toBeVisible();
});

it("clears the old account's drafts and ignores delayed private reads on an owner switch", async () => {
  active = [initial];
  await open();
  fireEvent.click(button("+3%"));
  expect(field()).toHaveValue("51500.00");
  let finish!: () => void;
  api.get.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { finish = resolve; });
    return { data: [initial] };
  });
  fireEvent.click(button("刷新提醒"));
  await waitFor(() => expect(finish).toBeDefined());
  account = { ...account, user: { ...wallet.user, id: "other" } };
  active = [];
  cache.setQueryData(["exchange", "portfolio"], account);
  await waitFor(() => expect(button("价格提醒")).toHaveAttribute("aria-expanded", "false"));
  fireEvent.click(button("价格提醒"));
  await screen.findByText("暂无价格提醒");
  await act(async () => finish());
  expect(field()).toHaveValue("");
  expect(screen.queryByText("≥ 50,500.00")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
