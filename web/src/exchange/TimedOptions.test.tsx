import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { TimedOptionSettings, TimedOptions } from "./TimedOptions";

const { run } = vi.hoisted(() => ({ run: vi.fn() }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, run }) }));
vi.mock("../api/client", () => ({ api: { get: vi.fn(), put: vi.fn() } }));

const rates = { 120: null, 300: 1500, 600: 2500, 1200: 3000, 1800: null };
const showModal = HTMLDialogElement.prototype.showModal;
beforeEach(() => { HTMLDialogElement.prototype.showModal = function () { this.open = true; }; });
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.resetAllMocks();
});

function open(view: ReactNode) {
  const query = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  vi.mocked(api.get).mockResolvedValue({ data: { revision: 4, rates } });
  render(<MemoryRouter><QueryClientProvider client={query}>{view}</QueryClientProvider></MemoryRouter>);
}

it("requires an enabled expiry and submits the reviewed USDT amount and direction", async () => {
  run.mockResolvedValue("confirmed");
  open(<TimedOptions market={btc} snapshot={quotes} wallet={wallet} />);
  const expiry = await screen.findByLabelText("结算期");
  expect(within(expiry).getAllByRole("option").map(item => item.textContent)).toEqual([
    "120 秒", "300 秒", "10 分钟", "20 分钟", "30 分钟",
  ]);
  expect(screen.getByRole("button", { name: "看涨" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "25%" })).toBeDisabled();
  fireEvent.change(expiry, { target: { value: "600" } });
  fireEvent.click(screen.getByRole("button", { name: "25%" }));
  expect(screen.getByLabelText("下单金额（USDT）")).toHaveValue("2300.00");
  expect(screen.getByText("+575 USDT")).toBeVisible();
  fireEvent.change(screen.getByLabelText("下单金额（USDT）"), { target: { value: "20.00" } });
  expect(screen.getByText("+5 USDT")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "看跌" }));
  const review = screen.getByRole("dialog", { name: "核对期权订单" });
  expect(review).toHaveTextContent("看跌 · 10 分钟");
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(within(review).getByRole("button", { name: "确认下单" }));
  expect(run).toHaveBeenCalledTimes(1);
  expect(run).toHaveBeenCalledWith({ action: "place", order: {
    symbol: btc.symbol, quoted_at: quotes.time, product: "options", side: "PUT", duration: 600,
    stake_usdt: "20.00", return_bps: 2500,
  } });
});

it("saves percentages as basis points and leaves unconfigured periods disabled", async () => {
  vi.mocked(api.put).mockResolvedValue({ data: { revision: 5, rates: { ...rates, 120: 1025 } } });
  open(<TimedOptionSettings />);
  fireEvent.change(await screen.findByLabelText(/120 秒/), { target: { value: "10.25" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(await screen.findByText("期权盈利比例已保存。")).toBeVisible();
  expect(api.put).toHaveBeenCalledWith("/exchange/admin/options/terms", { revision: 4, rates: { ...rates, 120: 1025 } });
});
