import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../store/auth";
import { PrivacyPanel } from "./Privacy";
import { wallet } from "./fixtures.testdata";

const { api, downloadBlob } = vi.hoisted(() => ({ api: { get: vi.fn(), post: vi.fn() }, downloadBlob: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./CsvButton", () => ({ downloadBlob }));

const { id, email } = wallet.user;
const policy = { user_id: id, retention_days: 30, factor_required: false, blockers: [] };
const archive = new Blob([JSON.stringify({ user_id: id, content: "private note" })], { type: "application/json" });
const exportResponse = { data: archive, headers: { "x-export-owner": id } };
const password = "fixture-only-password";
const factor = "fixture-backup-code";
const error = (code: string) => ({ response: { data: { error: { code } } } });
function binaryError(code: string) {
  const body = JSON.stringify(error(code).response.data);
  const data = Object.assign(new Blob([body], { type: "application/json" }), { text: async () => body });
  return { isAxiosError: true, response: { data } };
}
let cache: QueryClient;
const originalShow = HTMLDialogElement.prototype.showModal;

function open() {
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/security"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <PrivacyPanel id={id} email={email} onExport={vi.fn()} />
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useAuth.getState().setToken("trial-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.get.mockResolvedValue({ data: policy });
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  HTMLDialogElement.prototype.showModal = originalShow;
  localStorage.clear();
  sessionStorage.clear();
  vi.resetAllMocks();
});

const button = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => fireEvent.click(button(name));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

async function enter(action: "close" | "export") {
  const page = open();
  fireEvent.click(await screen.findByRole("button", { name: action === "close" ? "注销试用账户" : "导出我的数据" }));
  if (action === "close") {
    expect(screen.queryByLabelText("当前密码")).toBeNull();
    click("继续验证身份");
    fill("重新输入账户邮箱", email);
  }
  fill("当前密码", password);
  return page;
}

it.each([{ ...policy, user_id: "other" }, { ...policy, blockers: null }, { ...policy, factor_required: undefined }])(
  "fails closed when the policy is malformed or belongs to another owner", async data => {
    api.get.mockResolvedValue({ data });
    open();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByText("注销试用账户")).toBeNull();
    expect(screen.queryByText("导出我的数据")).toBeNull();
  },
);

it("keeps unknown restrictions blocking, offers direct routes and refreshes eligibility", async () => {
  api.get.mockResolvedValueOnce({ data: { ...policy, blockers: ["active_plans", "staff_role", "not_invited"] } });
  open();
  expect(await screen.findByRole("button", { name: "注销试用账户" })).toBeDisabled();
  expect(screen.getByText(/解除后台角色/)).toBeVisible();
  expect(screen.getByText(/没有已验证的试用邀请/)).toBeVisible();
  expect(screen.getByText("我的跟单")).toHaveAttribute("href", "/copy-trading?tab=mine");
  expect(screen.getByText("我的机器人")).toHaveAttribute("href", "/bots?tab=mine");
  expect(screen.getByText("我的策略")).toHaveAttribute("href", "/strategies?tab=mine");
  api.get.mockResolvedValueOnce({ data: { ...policy, blockers: ["new_rule"] } });
  click("刷新注销条件");
  await waitFor(() => expect(button("刷新注销条件")).toBeEnabled());
  expect(button("注销试用账户")).toBeDisabled();
  click("刷新注销条件");
  await waitFor(() => expect(button("注销试用账户")).toBeEnabled());
});

it("reauthenticates exports, handles a newly required factor and avoids storing the archive or credentials", async () => {
  api.post.mockRejectedValueOnce(binaryError("incorrect_password")).mockRejectedValueOnce(binaryError("factor_required"))
    .mockRejectedValueOnce(binaryError("invalid_factor")).mockResolvedValueOnce(exportResponse);
  await enter("export");
  click("下载 JSON 文件");
  await screen.findByText("当前密码不正确。");
  fill("当前密码", password);
  click("下载 JSON 文件");
  expect(await screen.findByLabelText("动态验证码或备用码")).toBeRequired();
  expect(screen.getByLabelText("当前密码")).toHaveValue("");
  fill("当前密码", password);
  fill("动态验证码或备用码", "bad-code");
  click("下载 JSON 文件");
  await screen.findByText(/验证码无效/);
  expect(screen.getByLabelText("动态验证码或备用码")).toHaveValue("");
  fill("当前密码", password);
  fill("动态验证码或备用码", factor);
  click("下载 JSON 文件");
  await screen.findByRole("status");
  expect(api.post).toHaveBeenLastCalledWith("/exchange/privacy/export",
    { current_password: password, factor }, expect.objectContaining({ responseType: "blob", signal: expect.any(AbortSignal) }));
  expect(downloadBlob).toHaveBeenCalledWith(archive, "personal-data.json");
  expect(downloadBlob.mock.calls[0][0]).toBe(archive);
  const stored = JSON.stringify([sessionStorage, localStorage, cache.getQueriesData({})]);
  for (const item of [password, factor, "private note"]) expect(stored).not.toContain(item);
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
});

it.each([{ data: archive, headers: { "x-export-owner": "another" } },
  { ...exportResponse, data: new Blob(["html"], { type: "text/html" }) },
  { ...exportResponse, headers: {} }])("rejects unexpected archive content or ownership", async response => {
  api.post.mockResolvedValue(response);
  await enter("export");
  click("下载 JSON 文件");
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(downloadBlob).not.toHaveBeenCalled();
});

it("clears sensitive fields after failed authentication and checks the email before sending", async () => {
  api.get.mockResolvedValue({ data: { ...policy, factor_required: true } });
  api.post.mockRejectedValue(error("invalid_factor"));
  await enter("close");
  fill("重新输入账户邮箱", "other@example.invalid");
  fill("动态验证码或备用码", factor);
  click("确认永久注销");
  expect(await screen.findByRole("alert")).toHaveTextContent("请输入当前账户的邮箱");
  expect(api.post).not.toHaveBeenCalled();
  fill("重新输入账户邮箱", email);
  click("确认永久注销");
  await screen.findByText(/验证码无效/);
  expect(screen.getByLabelText("当前密码")).toHaveValue("");
  expect(screen.getByLabelText("动态验证码或备用码")).toHaveValue("");
  expect(api.post).toHaveBeenCalledWith("/exchange/privacy/close",
    { confirm_email: email, current_password: password, factor }, expect.anything());
  expect(useAuth.getState().token).toBe("trial-fixture");
});

it("refreshes blockers if orders were placed while confirming", async () => {
  api.post.mockRejectedValue(error("privacy_blocked"));
  await enter("close");
  api.get.mockResolvedValue({ data: { ...policy, blockers: ["active_orders"] } });
  click("确认永久注销");
  expect(await screen.findByRole("alert")).toHaveTextContent("账户状态已变化");
  await screen.findByText("当前委托");
  expect(button("注销试用账户")).toBeDisabled();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it.each([new Error("offline"), { isAxiosError: true, response: { status: 503, data: { error: { code: "internal" } } } }])(
  "never retries an uncertain closure or reports success", async failure => {
    api.post.mockRejectedValue(failure);
    await enter("close");
    click("确认永久注销");
    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认");
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(useAuth.getState().token).toBe("trial-fixture");
  },
);

it.each(["export", "close"] as const)("ignores a late %s upon session change", async action => {
  let finish!: () => void;
  api.post.mockImplementation(() => new Promise(resolve => {
    finish = () => resolve({ status: 204, ...exportResponse });
  }));
  await enter(action);
  const name = action === "close" ? "确认永久注销" : "下载 JSON 文件";
  click(name);
  expect(button("处理中…")).toBeDisabled();
  await act(async () => { useAuth.getState().setToken("new-account"); finish(); });
  expect(useAuth.getState().token).toBe("new-account");
  expect(downloadBlob).not.toHaveBeenCalled();
});

it("signs out on 204 and purges only this owner's browser data, including legacy and chart keys", async () => {
  const keys = [
    [localStorage, ["fd-exchange-pending-v2:" + id, "fd-practice:" + id + ":swipe",
      "fd-paper-terminal-v2:" + id, "fd-paper-lines-v1:" + id + ":spot:BTCUSDT:1h"]],
    [sessionStorage, ["fd-first-trade:" + id + ":0", "fd-exchange-research-v1:" + id, "fd-exchange-pending-v1" + id]],
  ] as const;
  for (const [storage, names] of keys) for (const name of names) {
    storage.setItem(name, "mine");
    storage.setItem(name.replace(id, id + "2"), "theirs");
  }
  localStorage.setItem("fd-exchange-language", "shared");
  api.post.mockResolvedValue({ status: 204 });
  cache.setQueryData(["exchange", "versions", id], "private data");
  await enter("close");
  click("确认永久注销");
  await waitFor(() => expect(useAuth.getState().closed).toBe(true));
  expect(useAuth.getState().token).toBeNull();
  expect(cache.getQueryData(["exchange", "versions", id])).toBeUndefined();
  expect(sessionStorage.getItem("fd-paper-trading-auth")).not.toContain("trial-fixture");
  expect(sessionStorage.getItem("fd-paper-trading-auth")).not.toContain("closed");
  for (const [storage, names] of keys) for (const name of names) {
    expect(storage.getItem(name)).toBeNull();
    expect(storage.getItem(name.replace(id, id + "2"))).toBe("theirs");
  }
  expect(localStorage.getItem("fd-exchange-language")).toBe("shared");
});
