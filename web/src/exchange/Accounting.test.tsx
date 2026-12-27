import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import { accountingPath, dailyCsv, difference, exact, type Book, type Closing, type Report } from "./accountingModel";
import Accounting from "./Accounting";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const dialog = HTMLDialogElement.prototype.showModal;
const snapshot: Book = {
  available: "9200", funding: "50", net_flow: "310", reserved: "260", margin: "0", premium: "0", copy_cash: "0",
  holdings: [{ symbol: "BTCUSDT", quantity: "0.01", locked: "0", cost_basis: "490" }],
  currencies: [{ asset: "JPY", amount: "1500" }], plans: [], positions: [],
  orders: [{ id: "order-3", symbol: "ETHUSDT", product: "spot", side: "BUY", quantity: "1", collateral: "260" }],
};
const closing: Closing = {
  day: "2026-12-11", opening: "9500", change: "-300.00", closing: "9200", flow: "0", fees: "0.02",
  first_sequence: 4, last_sequence: 6, entries: 3, closed: false, snapshot,
};
const check = { code: "available", key: null, sequence: 6, expected: "9200", actual: "9200", ok: true };
const clean: Report = {
  checked_at: wallet.time, sequence: 6, source: "local_synthetic", ok: true, issue_count: 0, issues: [],
  checks: [check], days: [closing], snapshot,
};
let report: Report;
let client: QueryClient;
function openPage() {
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={["/accounting"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider><Routes>
        <Route path="/accounting" element={<Accounting />} />
        <Route path="/login" element={<p>Sign in</p>} />
      </Routes></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

beforeEach(() => {
  report = clean;
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  useAuth.getState().setToken("tester");
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/markets")) return { data: quotes };
    if (path.endsWith("/portfolio")) return { data: { ...wallet, sequence: 6 } };
    if (path === accountingPath) return { data: report };
    if (path === accountingPath + "/entries/6") return { data: {
      sequence: 6, kind: "BUY", time: wallet.time, quantity: "0.01", amount: "-500", balance: "9200",
    } };
    if (path === accountingPath + "/days") return { data: { days: [{ ...closing, day: "2026-10-29", closed: true }] } };
    throw { response: { status: 404 } };
  });
  api.post.mockResolvedValue({ data: clean });
});
afterEach(() => {
  cleanup();
  client.clear();
  HTMLDialogElement.prototype.showModal = dialog;
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it("guards all accounting endpoints behind the signed-in wallet", async () => {
  useAuth.getState().logout();
  openPage();
  expect(await screen.findByText("Sign in")).toBeVisible();
  expect(api.get.mock.calls.some(([path]) => path.startsWith(accountingPath))).toBe(false);
  expect(api.post).not.toHaveBeenCalled();
});

it("links to unverifiable legacy fills without claiming a clean P&L audit", async () => {
  report = { ...clean, unverified_pnl: 6 };
  openPage();
  expect(await screen.findByText(/历史盈亏未完全核实/)).toBeVisible();
  expect(screen.queryByText("账实相符")).not.toBeInTheDocument();
  const status = screen.getByText(/缺少原始成交记录/).parentElement!;
  fireEvent.click(within(status).getByRole("button", { name: "#6" }));
  expect(await screen.findByRole("dialog")).toHaveTextContent("#6");
});

it("prioritizes differences, opens the original entry and handles a missing entry", async () => {
  report = { ...clean, ok: false, source: "public", issue_count: 2, issues: [
    { ...check, actual: "9199.99999999", ok: false },
    { ...check, code: "entry", actual: "0", expected: "1", sequence: 2, ok: false },
  ] };
  openPage();
  expect(await screen.findByText(/发现差异/)).toHaveTextContent("2");
  expect(within(screen.getByRole("table")).getByText("-0.00000001")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  click("#2");
  expect(await screen.findByRole("alert")).toHaveTextContent("找不到该笔流水");
  click("#6");
  expect(await screen.findByRole("dialog")).toHaveTextContent("#6");
  expect(api.get).toHaveBeenCalledWith(accountingPath + "/entries/6", expect.anything());
});

it("keeps the prior report on errors and reconciles only on request", async () => {
  report = { ...clean, ok: false, issue_count: 1, issues: [{ ...check, ok: false, expected: "100" }] };
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "rate_limited" } } } });
  openPage();
  await screen.findByText(/发现差异/);
  click("每日结单");
  expect(screen.getByText(/有未解决的差异/)).toBeVisible();
  click("重新对账");
  expect(await screen.findByRole("alert")).toHaveTextContent("上次结果");
  click("重新对账");
  expect(await screen.findByText("账实相符")).toBeVisible();
  expect(api.post).toHaveBeenCalledWith(accountingPath + "/reconcile", null, expect.anything());
  expect(screen.queryByRole("alert")).toBeNull();
  click("账户快照");
  expect(screen.getByText("order-3")).toBeVisible();
  expect(screen.getByText("JPY")).toBeVisible();
});

it("pages by day, keeps the selected snapshot distinct from current balances and validates sequence input", async () => {
  const days = Array.from({ length: 31 }, (_, i) => ({
    ...closing, day: new Date(Date.UTC(2026, 11, 11 - i)).toISOString().slice(0, 10), closed: i > 0,
    snapshot: { ...snapshot, available: String(5000 + i) },
  }));
  report = { ...clean, days };
  openPage();
  await screen.findByText("账实相符");
  const search = screen.getByRole("button", { name: "查流水" });
  fireEvent.change(screen.getByLabelText("流水号"), { target: { value: "-2" } });
  expect(search).toBeDisabled();
  fireEvent.change(screen.getByLabelText("流水号"), { target: { value: "6" } });
  expect(search).toBeEnabled();
  click("每日结单");
  click("下一页");
  expect(await screen.findByText("2026-10-29")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(accountingPath + "/days", expect.objectContaining({
    params: { before: days[30].day },
  }));
  click("上一页");
  await waitFor(() => expect(screen.getAllByText("查看快照")).toHaveLength(31));
  fireEvent.click(screen.getAllByText("查看快照")[1]);
  expect(screen.getByText("5,001")).toBeVisible();
  expect(screen.getByText("9,200")).toBeVisible();
  click("返回日结");
  expect(screen.getByText("未日结")).toBeVisible();
});

it("keeps exact decimal differences and exports only numeric and date cells", () => {
  expect(exact("999999999.00000001")).toBe("999999999.00000001");
  expect(difference({ ...check, actual: "9200.00000001" })).toBe("+0.00000001");
  expect(difference({ ...check, actual: "99999999999999999999.00000001", expected: "0" })).toBe("+99999999999999999999.00000001");
  const lines = dailyCsv([closing, { ...closing, fees: "=2+3", day: "+123" }]).split("\r\n");
  expect(lines[1]).toBe("2026-12-11,0,9500,-300.00,9200,0.02,0,3,4,6");
  expect(lines[2]).toBe(",0,9500,-300.00,9200,,0,3,4,6");
});
