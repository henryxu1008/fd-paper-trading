import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import Admin from "./Admin";
import Recover from "./Recover";
import Security from "./Security";
import { TrialProvider } from "./TrialProvider";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const originalShow = HTMLDialogElement.prototype.showModal;
const other = { id: "other", device: "Other device", current: false, created_at: 1, last_seen: 2, expires_at: 3 };
const here = { ...other, id: "current", device: "My device", current: true };
const target = {
  id: "user-2", email: "practice@example.invalid", is_admin: false, is_active: true, role: "member",
  available: "1000", funding: "10.1", sessions: 2, created_at: 1,
};
const userList = { users: [target, { ...target, id: wallet.user.id, email: wallet.user.email, role: "admin", is_admin: true },
  { ...target, id: "admin-2", email: "admin@example.invalid", is_admin: true, role: "admin" }],
  active: 3, total: 3, next: null };
const pwd = "local example secret";
const code = "test-recovery-code";
let cache: QueryClient;

function Login() {
  return <span>{JSON.stringify(useLocation().state)}</span>;
}

const invitePath = "/exchange/admin/trial/invitations";
const policy = { user_id: wallet.user.id, retention_days: 15, factor_required: true, blockers: ["active_orders"] };
const pending = { id: "invitation-1", batch: "pilot-a", email: "invite@example.com", created_at: 1, expires_at: 3, status: "pending" };

function openPage(route: string, admin = false, trial = false) {
  const account = { ...wallet, user: { ...wallet.user, is_admin: admin } };
  api.get.mockImplementation(async (path: string) => {
    switch (path) {
      case "/auth/trial": return { data: { enabled: trial } };
      case invitePath: return { data: { limit: 5, registered: 3, pending: 1, batches: [
        { batch: "pilot-a", invited: 2, verified: 1, logged_in: 1, funded: 1, first_order: 1 },
        { batch: "pilot-b", invited: 2, verified: 1, logged_in: 0, funded: 0, first_order: 0 },
      ], items: [
        pending, { ...pending, id: "invitation-2", status: "used", email: target.email },
      ] } };
      case "/exchange/markets": return { data: quotes };
      case "/exchange/privacy": return { data: policy };
      case "/exchange/portfolio": return { data: account };
      case "/exchange/community/portal": return { data: {
        role: admin ? "admin" : "member", announcements: [], activities: [],
        permissions: admin ? ["users", "roles", "audit", "audit_export", "runtime", "incident_manage", "metrics_export", "operations",
          "analytics", "analytics_export", "support", "moderation"] : [],
      } };
      case "/exchange/security": return { data: { sessions: [here, other], recovery_enabled: false,
        email_delivery: false, email_verified: false,
        events: [{ action: "login", device: here.device, time: 1 },
          ...(trial ? [{ action: "trial_manual_join", device: here.device, time: 1 }] : [])] } };
      case "/exchange/admin/users": return { data: userList };
      case "/exchange/admin/audit": return { data: { before: 21, items: [
        { id: 21, time: 1, actor: wallet.user.email, target: target.email, action: "credit", amount: "5", reason: "Test adjustment" },
      ] } };
      default: throw new Error(path);
    }
  });
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={[route]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <TrialProvider><ExchangeProvider>
        <Routes>
          <Route path="/security" element={<Security />} />
          <Route path="/admin" element={<Admin />} />
          <Route path="/recover" element={<Recover />} />
          <Route path="/login" element={<Login />} />
        </Routes>
      </ExchangeProvider></TrialProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useAuth.getState().setToken("local-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.post.mockResolvedValue({ data: {} });
});
afterEach(() => {
  cleanup();
  cache.clear();
  HTMLDialogElement.prototype.showModal = originalShow;
  useAuth.getState().logout();
  vi.resetAllMocks();
});

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

it("explains manual account recovery without claiming a verified mailbox", async () => {
  openPage("/security", false, true);
  expect(await screen.findByText("邮箱未验证")).toBeVisible();
  expect(screen.getByText("已使用手动邀请码注册")).toBeVisible();
  expect(screen.getByText(/暂不能通过邮箱重置密码/)).toBeVisible();
  expect(screen.queryByText("已验证试用邮箱")).toBeNull();
});

it.each(["/security", "/admin"])("redirects guests without fetching private data from %s", async route => {
  useAuth.getState().logout();
  openPage(route);
  await screen.findByText(JSON.stringify({ from: route }));
  expect(api.get.mock.calls.every(([path]) => path === "/exchange/markets" || path === "/auth/trial")).toBe(true);
});

it("only offers data controls for trials, with reauthentication before download", async () => {
  openPage("/security#privacy", false, true);
  expect(await screen.findByText(/保留 15 天/)).toBeVisible();
  expect(screen.getByRole("button", { name: "注销试用账户" })).toBeDisabled();
  expect(screen.getByRole("link", { name: "当前委托" })).toHaveAttribute("href", "/wallet?tab=orders");
  click("导出我的数据");
  expect(screen.getByLabelText("动态验证码或备用码")).toBeRequired();
  expect(screen.getByLabelText("当前密码")).toBeRequired();
  expect(api.post).not.toHaveBeenCalled();
});

it("displays a recovery code once and keeps all credentials out of browser storage and query caches", async () => {
  api.post.mockResolvedValueOnce({ data: { code } });
  openPage("/security");
  fireEvent.click(await screen.findByRole("button", { name: "生成恢复码" }));
  expect(screen.queryByText("数据与隐私")).toBeNull();
  expect(api.get.mock.calls.some(([path]) => path === "/exchange/privacy")).toBe(false);
  fill("当前密码", pwd);
  click("确认生成");
  expect(await screen.findByText(code)).toBeVisible();
  expect(api.post).toHaveBeenCalledWith("/exchange/security/recovery", { current_password: pwd }, expect.anything());
  expect(screen.queryByLabelText("当前密码")).toBeNull();
  expect(screen.getByRole("button", { name: "关闭" })).toBeDisabled();
  click("我已保存");
  expect(screen.queryByText(code)).toBeNull();
  const stored = JSON.stringify([sessionStorage, localStorage, cache.getQueriesData({})]);
  expect(stored).not.toContain(pwd);
  expect(stored).not.toContain(code);
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
});

it("enrolls locally and discards the setup seed and backup codes after the one-time view", async () => {
  const setup = { secret: "test-setup-secret", uri: "otpauth://totp/Example?secret=test" };
  const codes = ["test-backup-code"];
  api.post.mockResolvedValueOnce({ data: setup }).mockResolvedValueOnce({ data: { codes } });
  openPage("/security");
  fireEvent.click(await screen.findByRole("button", { name: "绑定验证器" }));
  fill("当前密码", pwd);
  click("获取二维码");
  expect(await screen.findByText(setup.secret)).toBeVisible();
  expect(screen.queryByLabelText("当前密码")).toBeNull();
  fill("六位动态验证码", "001234");
  click("确认绑定");
  expect(await screen.findByText(codes[0])).toBeVisible();
  expect(screen.queryByText(setup.secret)).toBeNull();
  expect(screen.getByRole("button", { name: "关闭" })).toBeDisabled();
  expect(api.post).toHaveBeenLastCalledWith("/exchange/security/authenticator/enable",
    { code: "001234" }, expect.anything());
  click("我已保存");
  expect(screen.queryByText(codes[0])).toBeNull();
  const stored = JSON.stringify([sessionStorage, localStorage, cache.getQueriesData({})]);
  for (const value of [setup.secret, setup.uri, ...codes, pwd]) expect(stored).not.toContain(value);
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
});

it("confirms revocation, never offers self revocation, and reloads the sessions", async () => {
  openPage("/security");
  fireEvent.click(await screen.findByRole("button", { name: "退出此设备" }));
  expect(api.delete).not.toHaveBeenCalled();
  api.get.mockResolvedValueOnce({ data: { sessions: [here], events: [], recovery_enabled: true } });
  click("确认退出");
  expect(api.delete).toHaveBeenCalledWith("/exchange/security/sessions/other", expect.anything());
  expect(await screen.findByRole("button", { name: "重新生成恢复码" })).toBeEnabled();
  expect(screen.queryByText("退出此设备")).toBeNull();
  expect(screen.getByText("退出其他设备")).toBeDisabled();
});

it("signs out other sessions without ending the current session", async () => {
  openPage("/security");
  fireEvent.click(await screen.findByRole("button", { name: "退出其他设备" }));
  click("确认退出");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.post).toHaveBeenCalledWith("/exchange/security/revoke-others", {}, expect.anything());
  expect(useAuth.getState().token).toBe("local-fixture");
});

it("rejects short or mismatched passwords, then signs out and clears private queries", async () => {
  openPage("/security");
  fireEvent.click(await screen.findByRole("button", { name: "修改密码" }));
  fill("当前密码", "old secret");
  fill("新密码", "short");
  fill("确认新密码", "short");
  click("确认修改");
  expect(screen.getByRole("alert")).toHaveTextContent("12");
  fill("新密码", pwd);
  click("确认修改");
  expect(screen.getByRole("alert")).toHaveTextContent("不一致");
  expect(api.post).not.toHaveBeenCalled();
  fill("确认新密码", pwd);
  click("确认修改");
  await screen.findByText(JSON.stringify({ from: "/security" }));
  expect(api.post).toHaveBeenCalledWith("/exchange/security/password",
    { current_password: "old secret", new_password: pwd }, expect.anything());
  expect(useAuth.getState().token).toBeNull();
  const queries = cache.getQueriesData({ queryKey: ["exchange", "portfolio"] });
  expect(queries.every(([, data]) => data === undefined)).toBe(true);
});

it("sends the recovery secret only in the POST body and passes only email to login", async () => {
  useAuth.getState().logout();
  openPage("/recover");
  fill("邮箱", wallet.user.email);
  fill("恢复码", " " + code + " ");
  fill("新密码", pwd);
  fill("确认新密码", pwd);
  click("重置密码");
  await screen.findByText(JSON.stringify({ email: wallet.user.email }));
  expect(api.post).toHaveBeenCalledWith("/exchange/security/recover",
    { email: wallet.user.email, code, new_password: pwd }, expect.anything());
});

it.each([false, true])("never queries admin endpoints without staff permissions, trial=%s", async trial => {
  openPage("/admin", false, trial);
  expect(await screen.findByRole("alert")).toHaveTextContent("仅管理员");
  expect(api.get.mock.calls.some(([path]) => path.includes("/admin/"))).toBe(false);
});

it("lets trial administrators issue and revoke invitations without exposing credentials or changing user management", async () => {
  openPage("/admin", true, true);
  fireEvent.click(await screen.findByText("客户试用邀请", { selector: "summary" }));
  const panel = await screen.findByRole("region", { name: "客户试用邀请" });
  expect(await screen.findByRole("button", { name: "管理" })).toBeVisible();
  click("邀请客户");
  const email = "another@example.com";
  fill("邮箱", email.toUpperCase());
  fill("管理员密码", pwd);
  click("发送邀请");
  await screen.findByText(/邀请已提交/);
  expect(api.post).toHaveBeenCalledWith(invitePath, { email, current_password: pwd }, expect.anything());
  expect(api.get.mock.calls.filter(([path]) => path === invitePath)).toHaveLength(2);
  fireEvent.click(within(panel).getByText(/试用名额/));
  await waitFor(() => expect(within(panel).getByRole("button", { name: "撤销邀请" })).toBeEnabled());
  click("撤销邀请");
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent(pending.email);
  fill("管理员密码", pwd);
  fireEvent.click(within(dialog).getByRole("button", { name: "撤销邀请" }));
  await screen.findByText("已撤销试用邀请");
  expect(api.post).toHaveBeenLastCalledWith(invitePath + "/" + pending.id + "/revoke",
    { current_password: pwd }, expect.anything());
  expect(JSON.stringify([sessionStorage, localStorage, cache.getQueriesData({})])).not.toContain(pwd);
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
});

it("filters conversion using whole cohorts and preselects the batch on the invite form", async () => {
  openPage("/admin", true, true);
  fireEvent.click(await screen.findByText("客户试用邀请", { selector: "summary" }));
  const funnel = await screen.findByRole("group", { name: "客户试用进度" });
  expect(funnel).toHaveTextContent("25.0%");
  fireEvent.change(within(funnel).getByRole("combobox"), { target: { value: "pilot-a" } });
  expect(await screen.findByRole("group", { name: "客户试用进度" })).toHaveTextContent("50.0%");
  expect(api.get).toHaveBeenCalledWith(invitePath, expect.objectContaining({ params: { batch: "pilot-a" } }));
  click("邀请客户");
  const form = within(screen.getByRole("dialog"));
  expect(form.getByLabelText("试用批次")).toHaveValue("pilot-a");
  fireEvent.change(form.getByLabelText("试用批次"), { target: { value: "第二批_B" } });
  fill("邮箱", "join@example.com");
  fill("管理员密码", pwd);
  click("发送邀请");
  await screen.findByText(/邀请已提交/);
  expect(api.post).toHaveBeenCalledWith(invitePath,
    { email: "join@example.com", current_password: pwd, batch: "第二批_b" }, expect.anything());
});

it("never automatically reissues an invitation whose delivery was not confirmed", async () => {
  api.post.mockRejectedValueOnce(new Error("timeout"));
  openPage("/admin", true, true);
  fireEvent.click(await screen.findByText("客户试用邀请", { selector: "summary" }));
  fireEvent.click(await screen.findByText(/试用名额/));
  click("重新邀请");
  fill("管理员密码", pwd);
  click("发送邀请");
  expect(await screen.findByRole("alert")).toHaveTextContent("刷新邀请列表");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(invitePath, { email: pending.email, current_password: pwd }, expect.anything());
  expect(screen.queryByLabelText("管理员密码")).toBeNull();
});

it("requires an audit reason and drops the amount when switching from an adjustment to disable", async () => {
  openPage("/admin", true);
  fireEvent.click(await screen.findByRole("button", { name: "管理" }));
  expect(api.get.mock.calls.some(([path]) => path === invitePath)).toBe(false);
  fill("管理操作", "credit");
  fill("金额", "10");
  fill("管理操作", "disable");
  fill("管理员密码", pwd);
  fill("操作原因", "   ");
  click("确认操作");
  expect(screen.getByRole("alert")).toHaveTextContent("200");
  expect(api.post).not.toHaveBeenCalled();
  fill("操作原因", "Account review");
  click("确认操作");
  await screen.findByRole("status");
  expect(api.post.mock.calls[0][1]).toMatchObject({ action: "disable", reason: "Account review" });
  expect(api.post.mock.calls[0][1].amount).toBeUndefined();
});

it("protects privileged users and retries an ambiguous adjustment with the same id and a fresh password", async () => {
  api.post.mockRejectedValueOnce(new Error("timeout"));
  openPage("/admin", true);
  fireEvent.click(await screen.findByRole("button", { name: "管理" }));
  fill("管理操作", "debit");
  fill("金额", "10.10000001");
  fill("操作原因", " local adjustment ");
  fill("管理员密码", pwd);
  click("确认操作");
  expect(screen.getByRole("alert")).toHaveTextContent("余额不足");
  expect(api.post).not.toHaveBeenCalled();
  fill("金额", "0.00000001");
  click("确认操作");
  await screen.findByText(/结果未确认/);
  expect(screen.getByLabelText("管理员密码")).toHaveValue("");
  expect(screen.getByLabelText("金额")).toBeDisabled();
  const first = api.post.mock.calls[0][1];
  expect(first).toEqual({ action: "debit", amount: "0.00000001", reason: "local adjustment", password: pwd,
    request_id: expect.stringMatching(/^[0-9a-f-]{36}$/) });
  fill("管理员密码", pwd);
  click("确认操作");
  expect(await screen.findByRole("status")).toHaveTextContent(target.email);
  expect(api.post).toHaveBeenLastCalledWith("/exchange/admin/users/user-2", first, expect.anything());
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
});

it("searches users on submit and pages the audit log with its own cursor", async () => {
  openPage("/admin", true);
  await screen.findByText(target.email);
  fill("搜索邮箱", " practice ");
  click("搜索");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/exchange/admin/users",
    expect.objectContaining({ params: { q: "practice", offset: undefined } })));
  fireEvent.click(screen.getByRole("link", { name: "操作审计" }));
  expect(await screen.findByText("Test adjustment")).toBeVisible();
  click("下一页");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/exchange/admin/audit",
    expect.objectContaining({ params: { before: 21 } })));
});
