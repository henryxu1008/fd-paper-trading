import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import Bots from "./Bots";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const originalShow = HTMLDialogElement.prototype.showModal;
let cache: QueryClient;

function show(path = "/bots") {
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider><Bots /></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useAuth.getState().setToken("local-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.get.mockImplementation(async (path: string) => ({
    data: path.endsWith("/markets") ? quotes : wallet,
  }));
  api.post.mockImplementation(async (path: string) => ({
    data: path.endsWith("/preview")
      ? { grid: [{ buy: "49000", sell: "51000", quantity: "0", armed: true }], next_at: quotes.time + 86400 }
      : { id: "plan", replayed: false, event: "COPY_START", execution: { origin: "bot" } },
  }));
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  HTMLDialogElement.prototype.showModal = originalShow;
  vi.clearAllMocks();
});

it("only starts a validated grid after confirmation with the current settings", async () => {
  show();
  const start = await screen.findByRole("button", { name: "启动机器人" });
  await screen.findByText("等待买入");
  expect(start).toBeEnabled();
  const budget = screen.getByLabelText(/策略预算/);
  fireEvent.change(budget, { target: { value: "250" } });
  expect(start).toBeDisabled();
  fireEvent.change(budget, { target: { value: "400" } });
  fireEvent.change(screen.getByLabelText(/价格下限/), { target: { value: "50010" } });
  expect(start).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/价格下限/), { target: { value: "47000" } });
  await waitFor(() => expect(start).toBeEnabled());
  fireEvent.click(start);
  expect(screen.getByRole("dialog")).toHaveTextContent("47,000");
  expect(api.post.mock.calls.some(([path]) => path === "/exchange/bots")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "确认启动" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/bots", expect.objectContaining({
    request_id: expect.any(String), quoted_at: quotes.time, symbol: btc.symbol, bot: "grid",
    lower: "47000", count: 6, fixed: "50", budget: "400",
  }), expect.anything()));
});

it("submits a UTC recurring plan without any grid fields", async () => {
  show("/bots?tab=dca");
  const interval = await screen.findByLabelText("买入间隔");
  fireEvent.change(interval, { target: { value: "3" } });
  const start = screen.getByRole("button", { name: "启动机器人" });
  await waitFor(() => expect(start).toBeEnabled());
  fireEvent.click(start);
  fireEvent.click(screen.getByRole("button", { name: "确认启动" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/bots", {
    request_id: expect.any(String), quoted_at: quotes.time, symbol: btc.symbol, bot: "dca",
    fixed: "50", budget: "500", interval_bars: 3, stop_pct: undefined, take_pct: undefined,
  }, expect.anything()));
});

it("shows the missing depth timestamp for a waiting DCA period and links only filled paper entries", async () => {
  const plan = {
    id: "bot-1", leader: "bot-1", symbol: btc.symbol, origin: "bot", status: "RUNNING",
    budget: "100", fixed: "10", started_at: quotes.time - 86400, fresh: true, next_at: quotes.time,
    bot_settings: { bot: "dca", interval_bars: 1 },
    diagnostics: [
      { at: quotes.time, lane: "paper", status: "waiting", reason: "UNKNOWN_DEPTH_TIME",
        bar_end: quotes.time, sample: quotes.time, source: "binance_spot", depth_event_at: null },
      { at: quotes.time - 14400, lane: "paper", status: "blocked", reason: "TOO_SMALL", sequence: 110 },
      { at: quotes.time - 28800, lane: "paper", status: "filled", reason: "SIGNAL", sequence: 109,
        side: "BUY", quantity: "0.0002", cash_change: "-10", fee: "0.01" },
    ],
  };
  api.get.mockImplementation(async (path: string) => ({
    data: path.endsWith("/markets") ? quotes : { ...wallet, copies: [plan] },
  }));
  show("/bots?tab=mine");
  const toggle = await screen.findByText("执行诊断");
  expect(toggle.closest("summary")).toHaveTextContent("盘口时间未核实，等待新盘口");
  fireEvent.click(toggle);
  expect(screen.getByText("未核实")).toBeVisible();
  expect(screen.getByText("Binance 现货")).toBeVisible();
  expect(screen.getByText("-10 USDT")).toBeVisible();
  expect(screen.getByRole("link", { name: /查看练习订单/ })).toHaveAttribute("href", "/order-center?environment=paper&q=copy-109");
  expect(screen.queryByText(/copy-110/)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
