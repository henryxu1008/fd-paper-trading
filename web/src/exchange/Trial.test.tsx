import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { Auth, Registration } from "./Auth";
import Recover from "./Recover";
import { ModeRoute, TrialProvider } from "./TrialProvider";
import { directory } from "./navigationModel";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));

const email = "guest@example.com", password = "trial-example-only", code = "ABC012DE".repeat(4);
let cache: QueryClient;

function Location() {
  const { pathname, state } = useLocation();
  return <output>{JSON.stringify({ pathname, state })}</output>;
}

function open(pathname: string, hash = "") {
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      initialEntries={[{ pathname, hash, search: "?ref=welcome12345", state: { email: email.toUpperCase() } }]}>
      <TrialProvider>
        <Routes>
          <Route path="/register" element={<Registration />} />
          <Route path="/signin" element={<Auth />} />
          <Route path="/recover" element={<ModeRoute><Recover /></ModeRoute>} />
          <Route path="/venues" element={<ModeRoute localOnly><span>Local tools</span></ModeRoute>} />
          <Route path="*" element={<Location />} />
        </Routes>
      </TrialProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  cache = new QueryClient();
  api.get.mockResolvedValue({ data: { enabled: true } });
  api.post.mockResolvedValue({ data: {} });
});

afterEach(() => {
  cleanup();
  useAuth.getState().logout();
  cache.clear();
  vi.resetAllMocks();
});

const fill = (name: string, value: string) => fireEvent.input(screen.getByLabelText(name), { target: { value } });
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
function verifyPrivate() {
  const saved = JSON.stringify([localStorage, sessionStorage, cache.getQueriesData({})]);
  expect(saved).not.toContain(password);
  expect(saved).not.toContain(code);
  expect(cache.getMutationCache().getAll()).toHaveLength(0);
}

it("does not offer open registration on a malformed mode response and allows an explicit retry", async () => {
  api.get.mockResolvedValueOnce({ data: { enabled: "false" } });
  open("/register");
  expect(await screen.findByRole("button", { name: /连接失败/ })).toBeVisible();
  expect(screen.queryByLabelText("密码")).toBeNull();
  click("连接失败，重新加载");
  expect(await screen.findByLabelText("试用邀请码")).toBeVisible();
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/auth/trial", "/auth/trial"]);
});

it("keeps optional community referral codes confined to ordinary local practice", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  open("/register", "#invite=" + code);
  expect(await screen.findByLabelText("邀请码（选填）")).toHaveValue("WELCOME12345");
  expect(screen.queryByLabelText("试用邀请码")).toBeNull();
});

const publicMode = () => api.get.mockResolvedValue({ data: { enabled: true, public_signup: true } });

it("does not open public signup for a truthy string from an older or misconfigured server", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, public_signup: "true" } });
  open("/register");
  expect(await screen.findByLabelText("试用邀请码")).toBeRequired();
  expect(screen.queryByText("改用普通注册")).toBeNull();
});

it("registers public trial accounts with just email and password and ignores community referrals", async () => {
  publicMode();
  api.post.mockResolvedValueOnce({}).mockResolvedValueOnce({ data: { access_token: "public-user" } });
  open("/register");
  expect(await screen.findByRole("heading", { name: "注册账户" })).toBeVisible();
  expect(screen.getByText(/注册时不验证邮箱/)).toBeVisible();
  expect(screen.queryByLabelText(/邀请码/)).toBeNull();
  fill("密码", "too short");
  click("注册");
  expect(screen.getByRole("alert")).toHaveTextContent("12");
  expect(api.post).not.toHaveBeenCalled();
  fill("密码", password);
  click("注册");
  await waitFor(() => expect(useAuth.getState().token).toBe("public-user"));
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toStrictEqual([
    ["/auth/register", { email, password }], ["/auth/login", { email, password }],
  ]);
  expect(await screen.findByRole("status")).toHaveTextContent('"pathname":"/"');
  verifyPrivate();
});

it("offers public signup at login and defaults unverified users to recovery codes", async () => {
  publicMode();
  open("/signin");
  await waitFor(() => expect(cache.isFetching()).toBe(0));
  expect(screen.getByRole("link", { name: "去注册" })).toHaveAttribute("href", "/register");
  fireEvent.click(screen.getByRole("link", { name: "找回密码" }));
  expect(await screen.findByLabelText("恢复码")).toBeRequired();
  expect(screen.queryByText("发送重置码")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it.each([
  ["trial_capacity", "试用名额已满"],
  ["trial_invite_conflict", "此邮箱已预留名额"],
])("shows %s without retrying or attempting sign-in", async (error, message) => {
  publicMode();
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: error } } } });
  open("/register");
  await screen.findByLabelText("密码");
  fill("密码", password);
  click("注册");
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(api.post).toHaveBeenCalledTimes(1);
  verifyPrivate();
});

it("does not downgrade invalid invitations to public signups and only removes codes by explicit choice", async () => {
  publicMode();
  open("/register", "#invite=bad");
  expect(await screen.findByLabelText("试用邀请码")).toBeRequired();
  expect(screen.getByLabelText("试用邀请码")).toHaveValue("");
  fill("密码", password);
  click("注册");
  expect(api.post).not.toHaveBeenCalled();
  click("改用普通注册");
  expect(screen.queryByLabelText("试用邀请码")).toBeNull();
  click("使用已有邀请码");
  fill("试用邀请码", code);
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "trial_invalid_code" } } } });
  click("注册");
  expect(await screen.findByRole("alert")).toHaveTextContent("最新且未过期");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][1]).toEqual({ email, password, trial_code: code });
  click("改用普通注册");
  click("注册");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[1][1]).toStrictEqual({ email, password });
  verifyPrivate();
});

it.each([false, true])("consumes a valid invite link only on registration, public=%s", async publicSignup => {
  if (publicSignup) publicMode();
  api.post.mockResolvedValueOnce({}).mockResolvedValueOnce({ data: { access_token: "signed-in" } });
  open("/register", "#invite=" + code);
  expect(await screen.findByLabelText("试用邀请码")).toHaveValue(code);
  expect(screen.getByText("已从链接填入邀请码")).toBeVisible();
  fill("密码", password);
  click("注册");
  await waitFor(() => expect(useAuth.getState().token).toBe("signed-in"));
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    ["/auth/register", { email, password, trial_code: code }], ["/auth/login", { email, password }],
  ]);
  verifyPrivate();
});

it("does not auto-fill a malformed invitation link", async () => {
  open("/register", "#invite=" + code + "&invite=" + code);
  expect(await screen.findByLabelText("试用邀请码")).toHaveValue("");
  expect(screen.queryByText("已从链接填入邀请码")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("requires a trial invitation independent of the referral URL and posts it only once", async () => {
  api.post.mockResolvedValueOnce({}).mockResolvedValueOnce({ data: { access_token: "trial-user" } });
  open("/register");
  const invite = await screen.findByLabelText("试用邀请码");
  expect(invite).toHaveValue("");
  expect(screen.queryByLabelText("邀请码（选填）")).toBeNull();
  fill("密码", password);
  fill("试用邀请码", "invalid");
  click("注册");
  expect(api.post).not.toHaveBeenCalled();
  fill("试用邀请码", " " + code + " ");
  fill("密码", "short");
  click("注册");
  expect(screen.getByRole("alert")).toHaveTextContent("12");
  fill("密码", password);
  click("注册");
  await waitFor(() => expect(useAuth.getState().token).toBe("trial-user"));
  expect(await screen.findByRole("status")).toHaveTextContent('"pathname":"/"');
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    ["/auth/register", { email, password, trial_code: code }], ["/auth/login", { email, password }],
  ]);
  verifyPrivate();
});

it("keeps trial recovery non-enumerating and returns to sign-in without caching passwords or codes", async () => {
  open("/recover");
  fireEvent.click(await screen.findByRole("button", { name: "发送重置码" }));
  expect(await screen.findByRole("status")).toHaveTextContent("如果该邮箱符合条件");
  expect(screen.getByLabelText("邮箱")).toHaveAttribute("readonly");
  expect(screen.getByText(/验证器仍然有效/)).toBeVisible();
  fill("邮箱重置码", code);
  fill("新密码", password);
  fill("确认新密码", password);
  click("重置密码");
  expect(await screen.findByText(/login/)).toHaveTextContent(JSON.stringify({ pathname: "/login", state: { email, reset: true } }));
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    ["/auth/trial/request-reset", { email }], ["/auth/trial/reset", { email, code, new_password: password }],
  ]);
  expect(useAuth.getState().token).toBeNull();
  verifyPrivate();
});

it("accepts an existing reset code without requesting a replacement and keeps saved recovery available", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "trial_invalid_code" } } } });
  open("/recover");
  fireEvent.click(await screen.findByRole("button", { name: "已有重置码" }));
  fill("邮箱重置码", code);
  fill("新密码", password);
  fill("确认新密码", password);
  click("重置密码");
  expect(await screen.findByRole("alert")).toHaveTextContent("最新且未过期");
  click("重新申请重置码");
  click("使用已保存的恢复码");
  expect(screen.getByLabelText("恢复码")).toHaveValue("");
  expect(screen.getByLabelText("新密码")).toHaveValue("");
  fill("恢复码", "saved-code");
  fill("新密码", password);
  fill("确认新密码", password);
  click("重置密码");
  await screen.findByText(/login/);
  expect(api.post.mock.calls.map(([url]) => url)).toEqual(["/auth/trial/reset", "/exchange/security/recover"]);
  verifyPrivate();
});

it("hides local-only pages from search and rejects deep links before mounting them", async () => {
  const paths = directory("BTCUSDT", true, true, false).searchable.map(item => item.to);
  for (const path of ["/developer", "/invitations", "/venues", "/connections"]) expect(paths).not.toContain(path);
  expect(paths).toContain("/admin");
  open("/venues");
  expect(screen.queryByText("Local tools")).toBeNull();
  expect(await screen.findByText(/pathname/)).toHaveTextContent('"pathname":"/"');
});
