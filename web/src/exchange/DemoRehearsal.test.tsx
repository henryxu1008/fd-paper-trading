import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { endpoint, type DemoReceipt, type DemoSite } from "./connectionOrders";
import { DemoRehearsal } from "./DemoRehearsal";

const api = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const reload = vi.fn();
const showModal = HTMLDialogElement.prototype.showModal;
const base = endpoint + "/okx/rehearsals/";
const id = "9cee9cb8-64b6-4065-97c0-1a8d9bb814d2";
const market = { bid: "50000", ask: "50000.1", tick: "0.1", step: "0.00000001", minimum: "0.00002",
  skew_ms: -87, price: "49000", quantity: "0.00005", value: "2.45" };
const password = "fixture-credential-only";
const receipt: DemoReceipt = {
  request_id: id, started_at: 1800000000, observed_at: 1800000002, cancel_at: 1800000003, finished_at: null,
  result: "pending", status: "cancel_pending", filled: "0", price: market.price, quantity: market.quantity, expires_at: null,
};

beforeEach(() => { HTMLDialogElement.prototype.showModal = function () { this.open = true; }; });
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.resetAllMocks();
  vi.useRealTimers();
});

function show(record?: DemoReceipt, enabled = true, configured = true, site: DemoSite | null = "global") {
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <DemoRehearsal email="demo@example.invalid" enabled={enabled} configured={configured}
      disabled={false} reload={reload} receipt={record} site={site} />
  </MemoryRouter>);
}
const button = (name: string) => screen.getByRole("button", { name });
const type = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
async function preview(seconds = 60) {
  show();
  api.post.mockResolvedValueOnce({ data: { market: { ...market, expires_at: Math.floor(Date.now() / 1000) + seconds },
    stage: "ready", review_id: id } });
  fireEvent.click(button("运行预检"));
  await screen.findByText("公开接口可达 · BTC/USDT");
}

it("offers an explicit public preview without configuring a key, never a placement", async () => {
  show(undefined, false, false);
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValueOnce({ data: { market, stage: "missing", review_id: null } });
  fireEvent.click(button("运行预检"));
  expect(await screen.findByText(/仅完成公开接口检查/)).toBeVisible();
  expect(screen.getByText("-87 ms")).toBeVisible();
  expect(screen.queryByText("核对演练委托")).toBeNull();
  expect(api.post).toHaveBeenCalledWith(base + "preview", {}, expect.anything());
});

it("does not offer a stale proposal for confirmation", async () => {
  await preview(-1);
  expect(screen.getByText(/预览或盘口已过期/)).toBeVisible();
  expect(screen.queryByText("核对演练委托")).toBeNull();
});

it("displays the serving region and does not submit a review from another site", async () => {
  show(undefined, true, true, "us");
  expect(screen.getByText(/US \/ AU · us\.okx\.com/)).toBeVisible();
  api.post.mockResolvedValueOnce({ data: { market: { ...market, site: "eea", expires_at: Date.now() / 1000 + 50 },
    stage: "ready", review_id: id } });
  fireEvent.click(button("运行预检"));
  expect(await screen.findByRole("alert")).toHaveTextContent("站点无效或已更改");
  expect(screen.queryByText("核对演练委托")).toBeNull();
  expect(api.post).toHaveBeenCalledWith(base + "preview", {}, expect.anything());
});

it("keeps the original site visible while blocking recovery on the wrong site", () => {
  show({ ...receipt, site: "eea" }, false, true, "us");
  expect(screen.getByText(/EEA · eea\.okx\.com/)).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("原站点和原密钥");
  expect(button("继续核对与撤单")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("sends only the password and exact phrase for the server's immutable review", async () => {
  await preview();
  fireEvent.click(button("核对演练委托"));
  type(/当前密码/, password);
  type(/手动输入/, "OKX DEMO ");
  expect(button("确认提交测试委托")).toBeDisabled();
  expect(screen.getByText("2.45 USDT")).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
  type(/手动输入/, "OKX DEMO");
  api.post.mockRejectedValueOnce(new Error("private transport response"));
  fireEvent.click(button("确认提交测试委托"));
  expect(await screen.findByRole("alert")).toHaveTextContent("请勿重复提交");
  expect(screen.queryByText(/private transport/)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post).toHaveBeenLastCalledWith(base + id + "/run", {
    current_password: password, confirmation: "OKX DEMO",
  }, expect.anything());
  expect(reload).toHaveBeenCalledOnce();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("核对演练委托")).toBeNull();
});

it("recovers the original request with new placements switched off", async () => {
  show(receipt, false);
  expect(screen.queryByText("运行预检")).toBeNull();
  fireEvent.click(button("继续核对与撤单"));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/不会重新下单/)).toBeVisible();
  expect(dialog.queryByLabelText(/手动输入/)).toBeNull();
  type(/当前密码/, password);
  api.post.mockResolvedValueOnce({ data: { ...receipt, result: "passed" } });
  fireEvent.click(dialog.getByRole("button", { name: "继续核对与撤单" }));
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(api.post).toHaveBeenCalledWith(base + id + "/resume", { current_password: password }, expect.anything());
});

it("does not present expired historical evidence as a pass", () => {
  show({ ...receipt, status: "canceled", finished_at: 1800000005, expires_at: 1802592005, result: "expired" });
  expect(screen.getByText(/演练记录已过期/)).toBeVisible();
  expect(screen.queryByText("演练通过")).toBeNull();
  expect(screen.getByRole("link", { name: "查看发布验收" })).toHaveAttribute("href", "/venues?tab=checks");
});
