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
