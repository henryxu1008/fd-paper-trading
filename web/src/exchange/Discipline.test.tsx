import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import Discipline from "./Discipline";
import { disciplineKey, parseLimits, type DisciplineState } from "./disciplineState";

const api = vi.hoisted(() => ({ get: vi.fn(), request: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, portfolio: wallet }) }));

const showModal = HTMLDialogElement.prototype.showModal;
const state: DisciplineState = {
  now: 8200, day_start: 0, day_end: 86400, version: 3, cooldown_until: null,
  realized_pnl: "-0.50", max_loss: "0.50", max_orders: 5, orders: 4, blocked: ["discipline_loss"],
};
function renderPage() {
  const cache = new QueryClient();
  render(<QueryClientProvider client={cache}><MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <Discipline />
  </MemoryRouter></QueryClientProvider>);
  return cache;
}
beforeEach(() => {
  api.get.mockResolvedValue({ data: state });
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
});
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.resetAllMocks();
});

it("uses strict decimal inputs and only clears an explicitly blank limit", () => {
  expect(parseLimits("", " ")).toEqual({ max_orders: null, max_loss: null });
  expect(parseLimits("1000", "1000000000.00")).toEqual({ max_orders: 1000, max_loss: "1000000000.00" });
  expect(parseLimits("1", "0.01")).toEqual({ max_orders: 1, max_loss: "0.01" });
  for (const value of ["1.1", "01", "0", "1001", "Infinity"]) expect(parseLimits(value, "")).toBeUndefined();
  for (const value of ["1e2", "0.001", "-1", "0.00", "1000000000.01"]) expect(parseLimits("", value)).toBeUndefined();
});

it("shows an unknown daily loss without displaying an empty loss meter", async () => {
  api.get.mockResolvedValue({ data: { ...state, realized_pnl: null, blocked: ["discipline_evidence_gap"] } });
  renderPage();
  expect(await screen.findByText("结算记录不完整")).toBeVisible();
  expect(screen.getByText(/仍可撤单和减仓/)).toBeVisible();
  expect(screen.getAllByRole("progressbar")).toHaveLength(1);
});

it("retains the version opened for editing across background refresh and never caches passwords", async () => {
  const cache = renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "调整限额" }));
  const form = within(screen.getByRole("dialog"));
  const newer = { ...state, version: 4, orders: 5, blocked: ["discipline_orders"] };
  api.get.mockResolvedValue({ data: newer });
  cache.setQueryData(disciplineKey(wallet.user.id), newer);
  expect(await screen.findByText("今日新增风险指令已达上限。")).toBeVisible();
  api.request.mockRejectedValue({ isAxiosError: true, response: { status: 409, data: { error: { code: "discipline_conflict" } } } });
  fireEvent.change(form.getByLabelText("每日新增风险指令上限"), { target: { value: "8" } });
  fireEvent.change(form.getByLabelText("当前密码"), { target: { value: "test-password" } });
  const save = form.getByRole("button", { name: "保存限额" });
  fireEvent.click(save);
  expect(await form.findByRole("alert")).toHaveTextContent("设置已变化");
  expect(api.request.mock.calls[0][0].data.version).toBe(3);
  expect(form.getByLabelText("当前密码")).toHaveValue("");
  expect(form.getByLabelText("每日新增风险指令上限")).toHaveValue("8");
  expect(save).toBeDisabled();
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
});

it("requires a fresh status check on an ambiguous cooling-off response", async () => {
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: "开启冷静期" }));
  const form = within(screen.getByRole("dialog"));
  fireEvent.change(form.getByLabelText("持续时间"), { target: { value: "240" } });
  fireEvent.change(form.getByLabelText("当前密码"), { target: { value: "test-password" } });
  api.request.mockRejectedValue(new Error("Timeout"));
  api.get.mockResolvedValue({ data: { ...state, cooldown_until: 22600, version: 4, blocked: ["discipline_cooldown"] } });
  fireEvent.click(form.getByRole("button", { name: "确认开启" }));
  expect(await form.findByRole("alert")).toHaveTextContent("未收到保存确认");
  expect(await screen.findByText("冷静期内暂停新增风险。")).toBeVisible();
  expect(form.getByRole("button", { name: "确认开启" })).toBeDisabled();
  expect(api.request.mock.calls).toHaveLength(1);
  expect(api.request.mock.calls[0][0].data.minutes).toBe(240);
});
