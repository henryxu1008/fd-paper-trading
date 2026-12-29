import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import Messages from "./Messages";
import type { Message } from "./messageFormat";
import type { Portfolio } from "./types";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const fill: Message = {
  id: 20, time: btc.observed_at, read: false, kind: "BUY", category: "trade", price: btc.price,
  symbol: btc.symbol, quantity: "1.5", side: "BUY", product: "spot", sequence: 5,
};
const arrival: Message = {
  id: 22, time: btc.observed_at + 4, read: false, kind: "PRICE_ABOVE", category: "price",
  symbol: btc.symbol, target: "51000", price: "51001", product: "spot",
};
let cache: QueryClient;
let account: Portfolio;
let page: { items: Message[]; latest_id: number; unread: number; before: number | null };

function LoginRedirect() {
  return <span>{useLocation().state.from}</span>;
}

function renderMessages() {
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/messages?symbol=BTCUSDT"]}
      future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        <Routes>
          <Route path="/messages" element={<Messages />} />
          <Route path="/login" element={<LoginRedirect />} />
        </Routes>
      </ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  vi.stubGlobal("WebSocket", undefined);
  useAuth.getState().setToken("local-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  account = { ...wallet, inbox: { latest_id: 20, unread: 1, alerts: 0 } };
  page = { items: [fill], unread: 1, latest_id: 20, before: null };
  api.get.mockImplementation(async (path: string) => ({
    data: path.endsWith("markets") ? quotes : path.endsWith("portfolio") ? account :
      path.endsWith("messages") ? page : [],
  }));
  api.post.mockResolvedValue({ data: {} });
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

const button = (name: string) => screen.getByRole("button", { name });

it("returns guests to the selected market without querying a private inbox", async () => {
  useAuth.getState().logout();
  renderMessages();
  expect(await screen.findByText("/messages?symbol=BTCUSDT")).toBeVisible();
  expect(api.get.mock.calls.every(([path]) => path.endsWith("markets"))).toBe(true);
});

it("refreshes on background notices and marks only through the latest known message", async () => {
  renderMessages();
  const link = await screen.findByRole("link", { name: "资金流水 #5" });
  expect(link).toHaveAttribute("href", "/wallet?tab=history&symbol=BTCUSDT");
  page = { ...page, items: [arrival, fill], latest_id: 22, unread: 2 };
  account = { ...account, inbox: { latest_id: 22, unread: 2, alerts: 0, kind: "PRICE_ABOVE" } };
  cache.setQueryData(["exchange", "portfolio"], account);
  expect(await screen.findByText("目标价 51,000 USDT")).toBeVisible();
  expect(screen.getByText("价格 51,001 USDT")).toBeVisible();
  fireEvent.click(button("全部已读"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/messages/read", { through: 22 }, expect.anything()));
});

it("does not restore another device's read message from a delayed first page", async () => {
  account = { ...account, inbox: { ...account.inbox!, generation: 5 } };
  const normal = api.get.getMockImplementation()!;
  let complete!: () => void;
  const older = page;
  let first = true;
  api.get.mockImplementation(async (path: string) => {
    if (path !== "/exchange/messages" || !first) return normal(path);
    first = false;
    await new Promise<void>(resolve => { complete = resolve; });
    return { data: older };
  });
  renderMessages();
  await waitFor(() => expect(complete).toBeDefined());
  page = { ...page, items: [{ ...fill, read: true }], unread: 0 };
  account = { ...account, inbox: { ...account.inbox!, unread: 0, generation: 6 } };
  cache.setQueryData(["exchange", "portfolio"], account);
  await screen.findByRole("link", { name: "资金流水 #5" });
  complete();
  await waitFor(() => expect(cache.isFetching()).toBe(0));
  expect(button("仅未读 · 0")).toBeVisible();
  expect(screen.queryByRole("button", { name: "标为已读" })).toBeNull();
});

it("uses cursor pagination and clears the previous cursor on an unread filter change", async () => {
  page.before = 20;
  renderMessages();
  fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/exchange/messages",
    expect.objectContaining({ params: { category: "all", before: 20, unread: false } })));
  fireEvent.click(button("仅未读 · 1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/exchange/messages",
    expect.objectContaining({ params: { category: "all", before: undefined, unread: true } })));
});

it("rejects a wrong-side or off-tick price and submits a correctly rounded one-shot alert", async () => {
  renderMessages();
  const field = await screen.findByRole("textbox", { name: "目标价" });
  await screen.findByText("暂无价格提醒");
  for (const value of ["55000.001", "50000", "49999", "Infinity"]) {
    fireEvent.change(field, { target: { value } });
    expect(button("创建提醒")).toBeDisabled();
  }
  fireEvent.click(button("跌至"));
  fireEvent.click(button("−3%"));
  expect(field).toHaveValue("48500.00");
  fireEvent.click(button("创建提醒"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/alerts", {
    symbol: btc.symbol, target: "48500.00", direction: "below",
  }, expect.anything()));
  await waitFor(() => expect(field).toHaveValue(""));
});

it("links both price previews but requires a separate confirmation for each direction", async () => {
  renderMessages();
  const field = await screen.findByRole("textbox", { name: "目标价" });
  await screen.findByText("暂无价格提醒");
  fireEvent.change(field, { target: { value: "51250" } });
  expect(screen.getByRole("textbox", { name: "涨跌幅" })).toHaveValue("2.5");
  expect(button("涨至")).toHaveTextContent("51,250.00");
  expect(button("跌至")).toHaveTextContent("48,750.00");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(button("创建提醒"));
  await screen.findByText("提醒已创建");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenLastCalledWith("/exchange/alerts",
    { symbol: btc.symbol, target: "51250", direction: "above" }, expect.anything());
  fireEvent.click(button("跌至"));
  expect(field).toHaveValue("48750.00");
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(button("创建提醒"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post).toHaveBeenLastCalledWith("/exchange/alerts",
    { symbol: btc.symbol, target: "48750.00", direction: "below" }, expect.anything());
});

it("keeps active alerts removable if quotes cannot load", async () => {
  const normal = api.get.getMockImplementation()!;
  let removed = false;
  api.get.mockImplementation(async (path: string) => {
    if (path === "/exchange/markets") throw new Error("Quote unavailable");
    if (path === "/exchange/alerts") return { data: removed ? [] : [
      { id: "active", symbol: btc.symbol, target: "52000", direction: "above" },
    ] };
    return normal(path);
  });
  api.delete.mockImplementation(async () => { removed = true; });
  renderMessages();
  fireEvent.click(await screen.findByRole("button", { name: /删除提醒 BTCUSDT/ }));
  await screen.findByText("暂无价格提醒");
  expect(api.delete).toHaveBeenCalledWith("/exchange/alerts/active", expect.anything());
  expect(api.post).not.toHaveBeenCalled();
});
