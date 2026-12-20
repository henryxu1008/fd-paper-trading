import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import OrderCenter from "./OrderCenter";
import { lookup, path, rowKey, type CenterOrder, type Detail, type Page } from "./orderCenterModel";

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
    source: "manual", product: "spot", symbol: "BTCUSDT", side: "BUY", quantity: "1", price: "50000",
    client_id: "example-client", venue_order_id: null, filled: "0", active: true, status: "unknown",
    busy: false, updated_at: 1800000000, attention: "unknown", recoverable: true,
  };
  list = { owner_id: wallet.user.id, before: null, items: [row], accounts: ["desk"] };
  response = { owner_id: wallet.user.id, order: row, events: [], fees: [], attributed: null };
  api.get.mockImplementation(async url => ({ data: structuredClone(url === path ? list : response) }));
});
afterEach(() => { cleanup(); cache.clear(); vi.resetAllMocks(); });

function show() {
  render(<QueryClientProvider client={cache}><MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <OrderCenter />
  </MemoryRouter></QueryClientProvider>);
}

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
