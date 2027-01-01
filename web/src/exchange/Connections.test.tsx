import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Link, MemoryRouter } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import { endpoint, orderValue, type Order, type Snapshot } from "./connectionOrders";
import Connections from "./Connections";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, portfolio: wallet }) }));

const showModal = HTMLDialogElement.prototype.showModal;
const order: Order = {
  venue: "binance", request_id: "9cee9cb8-64b6-4065-97c0-1a8d9bb814d2", client_id: "FD123", venue_order_id: "42",
  side: "BUY", symbol: "BTCUSDT", status: "open", quantity: "0.002", price: "54321.00", filled: "0",
  created_at: 1700000000, updated_at: 1700000000,
};
let state: Snapshot;
let cache: QueryClient;

beforeEach(() => {
  cache = new QueryClient();
  state = { owner_id: wallet.user.id, connections: [
    { venue: "binance", configured: true, enabled: true, review_id: "a".repeat(64) }, { venue: "okx", configured: false, enabled: false },
  ], orders: [] };
  api.get.mockImplementation(async () => ({ data: { ...state } }));
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
});
afterEach(() => {
  cleanup();
  cache.clear();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.resetAllMocks();
});

function show(route = "/connections") {
  render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={[route]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <Link to="/connections?venue=binance&symbol=ETHUSDT">ETH ticket</Link>
    <Connections />
  </MemoryRouter></QueryClientProvider>);
}
const button = (name: string) => screen.getByRole("button", { name });
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
async function preview() {
  show();
  await screen.findByText("Binance Spot Testnet");
  type("委托价格 (USDT)", order.price);
  type("数量 (BTC)", order.quantity);
  fireEvent.click(button("核对练习委托"));
  type("当前密码", "test-fixture-only");
}

it("drops the previous confirmation when navigation changes the selected market", async () => {
  await preview();
  fireEvent.click(screen.getByText("ETH ticket"));
  expect(await screen.findByLabelText("数量 (ETH)")).toHaveValue("");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("takes only a supported market from the terminal and no draft terms", async () => {
  show("/connections?venue=binance&symbol=ETHUSDT&quantity=2&price=3");
  expect(await screen.findByLabelText("数量 (ETH)")).toHaveValue("");
  expect(screen.getByLabelText("委托价格 (USDT)")).toHaveValue("");
  expect(api.post).not.toHaveBeenCalled();
});

it("does not silently switch a stale market link to the first pair", async () => {
  show("/connections?venue=binance&symbol=UNSUPPORTED");
  await screen.findByText("Binance Spot Testnet");
  expect(screen.queryByLabelText("数量 (BTC)")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("filters configured symbols with venue rules while retaining old order display", async () => {
  const adapter = state.connections[0].adapter = {
    site: "global", environment: "demo", rest_host: "testnet.binance.vision",
    spot_symbols: ["ETHUSDT", "SOLUSDT"], products: ["spot"],
  };
  state.orders = [order];
  state.connections[0].stream = { phase: "recovering", updates: 13, reconnects: 2 };
  api.post.mockResolvedValueOnce({ data: { ok: true, adapter, instruments: [
    { symbol: "SOLUSDT", tick: "0.05", step: "0.01", minimum: "0.02", min_notional: "5" },
  ] } });
  show();
  await screen.findByText("私有推送 · 正在核对缺口");
  expect(screen.getByText("BTC/USDT")).toBeInTheDocument();
  fireEvent.click(button("测试连接"));
  await screen.findByText(/价格步长 0.05/);
  expect(screen.queryByRole("option", { name: "ETH/USDT" })).toBeNull();
  type("委托价格 (USDT)", "100.01");
  type("数量 (SOL)", "0.05");
  expect(button("核对练习委托")).toBeDisabled();
  type("委托价格 (USDT)", "100.00");
  fireEvent.click(button("核对练习委托"));
  expect(screen.getByRole("dialog")).toHaveTextContent("SOL/USDT");
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("keeps decimal order values exact and rejects invalid formats", () => {
  expect(orderValue("0.00000001", "0.00000001")).toBe("0.0000000000000001");
  expect(orderValue("9999999999.99999999", "9999999999.99999999")).toBe("99999999999999999800.0000000000000001");
  for (const bad of ["0.00", "012", "1e2", "12000000001", "1.000000009", "NaN", " 1", "-1", "1."]) {
    expect(orderValue(bad, "1")).toBeNull();
    expect(orderValue("1", bad)).toBeNull();
  }
});

it("isolates the test account and resets the ticket when switching to an unconfigured venue", async () => {
  show();
  await screen.findByText("Binance Spot Testnet");
  type("数量 (BTC)", order.quantity);
  fireEvent.click(screen.getByRole("button", { name: /OKX Demo/ }));
  expect(screen.getByText("FD_SANDBOX_OKX_OWNER=" + wallet.user.id)).toBeVisible();
  expect(screen.getByText("FD_SANDBOX_OKX_PASSPHRASE")).toBeVisible();
  expect(screen.getByText("FD_SANDBOX_OKX_SITE=global")).toBeVisible();
  fireEvent.click(screen.getByText("三项测试账户凭据在哪里获取？"));
  expect(screen.getByText(/自己设置 Passphrase/)).toBeVisible();
  expect(screen.getByText(/复制 API Key 和 Secret Key/)).toBeVisible();
  expect(screen.getByText(/若提示身份认证/)).toBeVisible();
  expect(screen.getByRole("link", { name: /打开 OKX 测试账户 API/ }))
    .toHaveAttribute("href", "https://www.okx.com/account/my-api?go-demo-trading=1");
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "测试连接" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Binance/ }));
  expect(screen.getByLabelText("数量 (BTC)")).toHaveValue("");
  expect(api.post).not.toHaveBeenCalled();
});

it("explains a restricted test connection without exposing the upstream message", async () => {
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 403, data: {
    error: { code: "sandbox_restricted", message: "private upstream message" },
  } } });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "测试连接" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("交易所限制当前环境访问");
  expect(screen.queryByText(/private upstream/)).toBeNull();
  expect(api.post).toHaveBeenCalledWith(endpoint + "/binance/check", {}, expect.anything());
});

it("requires password confirmation and retains the same ID after an incorrect password", async () => {
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 403,
    data: { error: { code: "incorrect_password", message: "private upstream message" } } } });
  await preview();
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText("108.642 USDT")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(button("确认练习下单"));
  expect(await dialog.findByRole("alert")).toHaveTextContent("当前密码不正确");
  expect(dialog.getByLabelText("当前密码")).toHaveValue("");
  expect(screen.queryByText(/private upstream/)).toBeNull();
  const request_id = api.post.mock.calls[0][1].request_id;
  state.orders = [{ ...order, request_id }];
  api.post.mockResolvedValueOnce({ data: state.orders[0] });
  type("当前密码", "test-fixture-only");
  fireEvent.click(button("确认练习下单"));
  await screen.findByText("已受理");
  expect(api.post).toHaveBeenLastCalledWith(endpoint + "/binance/orders", {
    request_id, review_id: "a".repeat(64), current_password: "test-fixture-only", price: order.price, quantity: order.quantity,
    side: "BUY", symbol: "BTCUSDT",
  }, expect.anything());
  expect(JSON.stringify(cache.getQueryCache().getAll().map(q => q.state))).not.toContain("test-fixture-only");
});

it("checks a timed-out order by its original ID without submitting it again", async () => {
  api.post.mockRejectedValueOnce(new Error("timeout"));
  await preview();
  fireEvent.click(button("确认练习下单"));
  const alert = await screen.findByRole("alert");
  const request_id = api.post.mock.calls[0][1].request_id;
  expect(alert).toHaveTextContent(request_id);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(button("核对练习委托")).toBeDisabled();
  state.orders = [{ ...order, request_id, status: "filled", filled: order.quantity }];
  api.post.mockResolvedValueOnce({ data: state.orders[0] });
  fireEvent.click(within(alert).getByRole("button", { name: "核对状态" }));
  expect(await screen.findByText("全部成交")).toBeVisible();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([
    endpoint + "/binance/orders", endpoint + "/binance/orders/" + request_id + "/refresh",
  ]);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "申请撤单" })).toBeNull();
});

it("blocks stale cancellations after a lost response until the exchange confirms the order", async () => {
  state.orders = [order];
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 502, data: { error: { code: "sandbox_auth" } } } });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "申请撤单" }));
  type("当前密码", "test-fixture-only");
  fireEvent.click(button("确认申请撤单"));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(order.request_id);
  expect(button("申请撤单")).toBeDisabled();
  state.orders = [{ ...order, status: "filled", filled: order.quantity }];
  api.post.mockResolvedValueOnce({ data: state.orders[0] });
  fireEvent.click(within(alert).getByRole("button", { name: "核对状态" }));
  expect(await screen.findByText("全部成交")).toBeVisible();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([
    endpoint + "/binance/orders/" + order.request_id + "/cancel", endpoint + "/binance/orders/" + order.request_id + "/refresh",
  ]);
  expect(screen.queryByRole("button", { name: "申请撤单" })).toBeNull();
});

it("locks confirmation after a conflict and refreshes the record without resubmission", async () => {
  await preview();
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409, data: { error: { code: "sandbox_conflict" } } } });
  fireEvent.click(button("确认练习下单"));
  expect(await screen.findByRole("alert")).toHaveTextContent("委托信息有冲突");
  expect(button("确认练习下单")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledTimes(2);
});

it("can request cancellation while new orders are disabled and never treats acceptance as cancellation", async () => {
  state.connections[0].enabled = false;
  state.orders = [order];
  show();
  fireEvent.click(await screen.findByRole("button", { name: "申请撤单" }));
  expect(screen.queryByRole("button", { name: "核对练习委托" })).toBeNull();
  type("当前密码", "test-fixture-only");
  state.orders = [{ ...order, status: "cancel_pending" }];
  api.post.mockResolvedValueOnce({ data: state.orders[0] });
  fireEvent.click(button("确认申请撤单"));
  expect(await screen.findByText("撤单待确认")).toBeVisible();
  expect(api.post).toHaveBeenCalledWith(endpoint + "/binance/orders/" + order.request_id + "/cancel",
    { current_password: "test-fixture-only" }, expect.anything());
  expect(screen.queryByText("已撤销")).toBeNull();
  expect(screen.queryByRole("button", { name: "申请撤单" })).toBeNull();
  expect(button("核对状态")).toBeEnabled();
});
