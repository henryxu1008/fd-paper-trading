import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { wallet } from "./fixtures.testdata";
import { TrialInvitations } from "./TrialInvitations";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const originalShow = HTMLDialogElement.prototype.showModal;
const endpoint = "/exchange/admin/trial/invitations";
const current_password = "only-in-unit-tests";
const row = { id: "ab123456-01", email: null, expires_at: 1700000000, batch: "pilot", delivery: "manual", status: "pending", initial_usdt: 10000 };
const result = [{ ...row, code: "ab".repeat(16) }, { ...row, id: "cd789012-02", code: "cd".repeat(16) }];
const copy = vi.fn();
const refresh = vi.fn();
let cache: QueryClient;

async function open(available: number | null = 3) {
  api.get.mockResolvedValue({ data: { registered: 1, pending: 1, limit: available === null ? null : available + 2,
    batches: [], email_delivery: false, items: [row] } });
  render(<QueryClientProvider client={cache}><TrialInvitations admin={wallet.user} refresh={refresh} /></QueryClientProvider>);
  const button = await screen.findByRole("button", { name: "生成邀请码" });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  return within(screen.getByRole("dialog"));
}
function fill(field: string, value: string) {
  fireEvent.change(within(screen.getByRole("dialog")).getByLabelText(field), { target: { value } });
}
function generate() {
  return screen.getByRole("button", { name: /^生成邀请码 ×/ });
}
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { clipboard: { writeText: copy } }));
});
afterEach(() => {
  cleanup();
  cache.clear();
  vi.unstubAllGlobals();
  HTMLDialogElement.prototype.showModal = originalShow;
  vi.resetAllMocks();
});

it("generates a batch without mail and supports one-time copy for each code, link, or whole batch", async () => {
  api.post.mockResolvedValueOnce({ data: { items: result } });
  await open();
  expect(screen.getByText(/外部邮件未启用/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "邀请客户" })).toBeNull();
  fill("生成数量", "2");
  fireEvent.click(generate());
  expect(api.post).not.toHaveBeenCalled();
  fill("管理员密码", current_password);
  fireEvent.click(generate());
  expect(await screen.findByText(result[0].code)).toBeVisible();
  expect(screen.getByText(/1\. 不绑定邮箱/)).toHaveTextContent("#ab123456");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(endpoint + "/manual", {
    count: 2, valid_days: 1, initial_usdt: 10000, current_password,
  }, expect.anything());
  const links = result.map(row => window.location.origin + "/register#invite=" + row.code);
  for (const [name, text] of [
    ["复制全部邀请码", result.map(row => row.code).join("\n")],
    ["复制全部链接", links.join("\n")], ["复制邀请码", result[0].code], ["复制邀请链接", links[0]],
  ]) {
    fireEvent.click(screen.getAllByRole("button", { name })[0]);
    await waitFor(() => expect(copy).toHaveBeenLastCalledWith(text));
  }
  expect(screen.queryByLabelText("管理员密码")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "我已保存" }));
  expect(refresh).toHaveBeenCalledOnce();
  expect(screen.queryByRole("dialog")).toBeNull();
  for (const secret of [current_password, ...result.map(row => row.code)]) {
    expect(JSON.stringify([localStorage, sessionStorage, cache.getQueriesData({})])).not.toContain(secret);
    expect(document.body).not.toHaveTextContent(secret);
  }
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
  fireEvent.click(screen.getByText(/试用名额/));
  expect(screen.queryByRole("button", { name: "重新邀请" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "撤销邀请" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("#ab123456");
  fill("管理员密码", current_password);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "撤销邀请" }));
  expect(api.post).toHaveBeenLastCalledWith(endpoint + "/" + row.id + "/revoke", { current_password }, expect.anything());
  expect(await screen.findByText("已撤销试用邀请")).toBeVisible();
});

it("checks remaining capacity, validity, grants and normalized email lists before submitting", async () => {
  const emails = ["guest@example.com", "second@example.com"];
  api.post.mockResolvedValueOnce({ data: { items: result.map((item, index) => ({
    ...item, email: emails[index], initial_usdt: 12000,
  })) } });
  const dialog = await open(2);
  for (const [name, invalid, valid] of [
    ["生成数量", "3", "1"], ["有效期（天）", "31", "30"], ["初始额度（USDT）", "0", "12000"],
    ["初始额度（USDT）", "1.5", "12000"],
  ]) {
    fill(name, invalid);
    expect(generate()).toBeDisabled();
    fill(name, valid);
    expect(generate()).toBeEnabled();
  }
  fill("使用范围", "email");
  expect(generate()).toBeDisabled();
  fill("客户邮箱", "GUEST@example.com\nguest@example.com");
  expect(generate()).toBeDisabled();
  expect(dialog.getByRole("alert")).toHaveTextContent("邮箱不能重复");
  fill("客户邮箱", "GUEST@example.com，second@example.com");
  expect(dialog.getByLabelText("生成数量")).toHaveValue(2);
  fill("管理员密码", current_password);
  fill("试用批次", "PILOT");
  fireEvent.click(generate());
  expect(await screen.findByText(result[0].code)).toBeVisible();
  expect(api.post).toHaveBeenCalledWith(endpoint + "/manual", {
    emails, count: 2, batch: "pilot", valid_days: 30, initial_usdt: 12000, current_password,
  }, expect.anything());
});

it("supports manual selection when clipboard access is denied", async () => {
  api.post.mockResolvedValueOnce({ data: { items: [result[0]] } });
  copy.mockRejectedValueOnce(new Error("Clipboard unavailable"));
  await open();
  fill("管理员密码", current_password);
  fireEvent.click(generate());
  fireEvent.click(await screen.findByRole("button", { name: "复制邀请链接" }));
  expect(await screen.findByRole("textbox")).toHaveValue(window.location.origin + "/register#invite=" + result[0].code);
  expect(screen.queryByRole("button", { name: "复制全部链接" })).toBeNull();
});

it("never replays a generation when its result is unknown", async () => {
  api.post.mockRejectedValueOnce(new Error("timeout"));
  await open();
  fill("管理员密码", current_password);
  fireEvent.click(generate());
  expect(await screen.findByRole("alert")).toHaveTextContent("刷新邀请列表");
  expect(api.post).toHaveBeenCalledOnce();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(refresh).toHaveBeenCalledOnce();
});

it("never presents a malformed batch as shareable or repeats its request", async () => {
  api.post.mockResolvedValueOnce({ data: { items: [result[0], { ...result[1], code: result[0].code }] } });
  await open();
  fill("生成数量", "2");
  fill("管理员密码", current_password);
  fireEvent.click(generate());
  expect(await screen.findByRole("alert")).toHaveTextContent("刷新邀请列表");
  expect(api.post).toHaveBeenCalledOnce();
  expect(document.body).not.toHaveTextContent(result[0].code);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("hides unlimited capacity while keeping the batch maximum", async () => {
  const dialog = await open(null);
  expect(screen.queryByText(/试用名额/)).toBeNull();
  expect(dialog.getByLabelText("生成数量")).toHaveAttribute("max", "50");
});

it("keeps the invitation list open when navigating to older pending codes", async () => {
  const data = { registered: 1, pending: 51, limit: null, batches: [], email_delivery: false };
  api.get.mockResolvedValueOnce({ data: { ...data, items: [row], has_more: true } })
    .mockResolvedValueOnce({ data: { ...data, items: [result[1]], has_more: false } });
  render(<QueryClientProvider client={cache}><TrialInvitations admin={wallet.user} refresh={refresh} /></QueryClientProvider>);
  fireEvent.click(await screen.findByText(/已注册/));
  fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
  expect(await screen.findByText(/cd789012/)).toBeVisible();
  expect(api.get).toHaveBeenLastCalledWith(endpoint, expect.objectContaining({ params: expect.objectContaining({ page: 2 }) }));
  expect(screen.getByRole("button", { name: "上一页" })).toBeEnabled();
});
