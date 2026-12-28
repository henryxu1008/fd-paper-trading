import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import Stress from "./Stress";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));

const row = {
  symbol: "BTCUSDT", category: "crypto", mark: "50000", projected: "45000", fresh: true, open: true,
  spot: "500", long: "0", short: "0", plans: "0", options: "0",
  shock_pct: "-10", change: "-50", warnings: 0, breaches: 0,
};
const report = {
  time: wallet.time, sequence: 2, equity: "9700", projected: "9650", change: "-50",
  changes: { spot: "-50", futures: "0", options: "0", copy_value: "0" },
  rows: [row], cross: null, projected_cross: null,
};
let cache: QueryClient;
function renderPage() {
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/stress"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider><Routes>
        <Route path="/stress" element={<Stress />} />
        <Route path="/login" element={<p>Sign in</p>} />
      </Routes></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  useAuth.getState().setToken("local-test");
  api.get.mockImplementation(async (path: string) => ({ data: path.endsWith("/markets") ? quotes : wallet }));
  api.post.mockResolvedValue({ data: report });
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it("requires a private wallet before requesting a scenario", async () => {
  useAuth.getState().logout();
  renderPage();
  expect(await screen.findByText("Sign in")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});

it("validates overrides, submits only explicit input and clears overrides on a preset", async () => {
  renderPage();
  expect(await screen.findByText("9,650")).toBeVisible();
  const field = screen.getByLabelText(/BTCUSDT 单独涨跌幅/);
  const submit = screen.getAllByRole("button", { name: "重新试算" })[0];
  fireEvent.change(field, { target: { value: "-100" } });
  expect(screen.getByRole("alert")).toHaveTextContent("99.99");
  expect(submit).toBeDisabled();
  fireEvent.change(field, { target: { value: "3.25" } });
  expect(screen.getByRole("status")).toHaveTextContent("重新试算");
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(submit);
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/exchange/stress",
    { shock_pct: "-10", overrides: { BTCUSDT: "3.25" } }, expect.anything()));
  fireEvent.click(screen.getByRole("button", { name: "0%" }));
  expect(await screen.findByLabelText(/BTCUSDT 单独涨跌幅/)).toHaveValue("");
  expect(api.post).toHaveBeenLastCalledWith("/exchange/stress", { shock_pct: "0", overrides: {} }, expect.anything());
});

it("displays stale marks, isolated liquidation counts and cross thresholds separately", async () => {
  api.post.mockResolvedValue({ data: {
    ...report, rows: [{ ...row, fresh: false, breaches: 2 }],
    cross: { ratio: "21" }, projected_cross: { ratio: "110", breach: true, equity: "70", maintenance: "77" },
  } });
  renderPage();
  expect(await screen.findByText(/休市或报价失效/)).toHaveTextContent("BTCUSDT");
  expect(screen.getByText(/全仓触及强平线/)).toBeVisible();
  expect(within(screen.getByRole("table")).getByText(/逐仓触线/)).toHaveTextContent("×2");
});

it("lets the account retry with a fresh quote and shows cash-only portfolios", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "feed_stale" } } } })
    .mockResolvedValueOnce({ data: { ...report, rows: [] } });
  renderPage();
  expect(await screen.findByRole("alert")).toHaveTextContent("行情过期");
  fireEvent.click(screen.getByRole("button", { name: "重新试算" }));
  expect(await screen.findByText(/当前没有持仓/)).toBeVisible();
});

it("separates cash, cross protection and per-lot edges on a stale hedge", async () => {
  const cross = { ratio: "20", stale: true, stress_pct: "5", cross_collateral: "70", stress_reserve: "85",
    spendable: "0", portfolio_margin: "105", stress_deficit: "5" };
  api.post.mockResolvedValue({ data: {
    ...report, rows: [{ ...row, fresh: false, linear_net: "-5", stress_reserve: "85", gross: "2500" }],
    gross: "2500", linear_net: "-5",
    assets: { available: "922", funding_account: "100", converted: "621", reserved: "30", copy_value: "11" },
    cross, projected_cross: { ...cross, ratio: "30", equity: "95", maintenance: "28.5", stress_deficit: "10" },
    positions: [{ id: "99dd124c-sample", symbol: "BTCUSDT", margin_mode: "cross", side: "LONG",
      quantity: "0.05", entry: "50000", leverage: 50, rate: "0.005", collateral: "50", offset: "0",
      value: "40", maintenance: "12.5", projected_maintenance: "11.25", change: "-250",
      direction: "above", liquidation_price: "55000", projected_liquidation_price: "52600", fresh: false }],
  } });
  renderPage();
  expect(await screen.findByText(/全仓行情异常/)).toBeVisible();
  expect(screen.getByText(/组合保证金缺口/)).toHaveTextContent("5 → 10");
  expect(screen.getByText("0 → 0")).toBeVisible();
  fireEvent.click(screen.getByText("查看权益构成"));
  expect(screen.getByText("621")).toBeVisible();
  fireEvent.click(screen.getByText(/99dd124c/));
  expect(screen.getByText("≥ 55,000 → ≥ 52,600")).toBeVisible();
  expect(screen.getByText("12.5 → 11.25")).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
});
