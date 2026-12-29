import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import { Social } from "./Social";
import type { Appeal, Post, Report } from "./socialData";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const oldDialog = HTMLDialogElement.prototype.showModal;
const me = "Paper-000000000001";
const author = "Paper-000000000002";
const listing = "c".repeat(32);
const post: Post = {
  id: 24, author, mine: false, text: "Testing <img src=x> on BTC", comments: 0, created_at: wallet.time,
  reported: false, saved: false, trader: null,
};
const report: Report = {
  id: 3, item_id: post.id, kind: "post", author, text: post.text, reason: "Need review", status: "open",
  created_at: wallet.time, decision: null, decided_at: null,
};
const hidden: Appeal = {
  id: report.id, item_id: post.id, kind: "post", text: post.text, withdrawn: false,
  status: "hidden", policy: "misleading", hidden_at: wallet.time,
  reason: null, appealed_at: null, response: null, reviewed_at: null,
};
const social = "/exchange/social";
let client: QueryClient;
let admin: boolean;
let items: Post[];
let reports: Report[];
let cases: Appeal[];

function open(url = "/social") {
  return render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[url]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider><Routes>
        <Route path="/social" element={<Social />} />
        <Route path="/login" element={<p>Login required</p>} />
      </Routes></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useAuth.getState().setToken("tester");
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  admin = false;
  items = [post];
  reports = [report];
  cases = [hidden];
  api.get.mockImplementation(async (path: string, options?: { params?: { view?: string; before?: number } }) => {
    if (path.endsWith("/markets")) return { data: quotes };
    if (path.endsWith("/portfolio")) return { data: {
      ...wallet, user: { ...wallet.user, is_admin: admin },
      copies: [
        { id: "private-id", origin: "strategy", alias: "MyPublicStrategy", publication_id: listing, status: "RUNNING" },
        { id: "private", origin: "strategy", alias: "StillPrivate", status: "RUNNING" },
        { id: "other", origin: "trader", alias: "OtherUser", publication_id: "foreign", status: "RUNNING" },
      ],
    } };
    if (path.endsWith("/traders")) return { data: { items: [] } };
    if (path === social + "/posts") {
      if (options?.params?.before) return { data: { items: [{ ...post, id: 1, text: "Older post" }], before: null, me } };
      const rows = options?.params?.view === "saved" ? items.filter(row => row.saved) : items;
      return { data: { items: rows, before: options?.params?.view === "all" ? 24 : null, me } };
    }
    if (path.endsWith("/comments")) return { data: { items: [], before: null } };
    if (path === social + "/reports") return { data: { items: reports, before: null } };
    if (path === social + "/cases" || path === social + "/appeals") return { data: { items: cases, before: null } };
    if (path === social + "/my-reports") return { data: { items: [{
      id: report.id, item_id: post.id, kind: "post", created_at: wallet.time, reason: "Own report",
      status: "hidden", decided_at: wallet.time,
    }], before: null } };
    if (path === social + "/profile/" + author) {
      return { data: { author, posts: 1, comments: 0, traders: [], mine: false } };
    }
    throw { response: { status: 404 } };
  });
  api.post.mockResolvedValue({ data: { id: 3, replayed: false } });
});

afterEach(() => {
  cleanup();
  client.clear();
  HTMLDialogElement.prototype.showModal = oldDialog;
  useAuth.getState().logout();
  vi.resetAllMocks();
});

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const change = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

it("requires login and does not fetch any social resources when signed out", async () => {
  useAuth.getState().logout();
  open("/social?tab=reports");
  expect(await screen.findByText("Login required")).toBeVisible();
  expect(api.get.mock.calls.some(([path]) => path.startsWith(social))).toBe(false);
});

it("submits only the appeal grounds, retries with the same receipt and keeps the reporter view private", async () => {
  open("/social?tab=cases");
  await screen.findByText(/误导性陈述/);
  expect(screen.queryByText("申诉复核")).toBeNull();
  expect(api.get.mock.calls.some(([path]) => path.endsWith("/appeals"))).toBe(false);
  click("提交申诉");
  const submit = screen.getByRole("button", { name: "确认 · 提交申诉" });
  change("申诉理由", "有误");
  expect(submit).toBeDisabled();
  change("申诉理由", "  My private appeal  ");
  api.post.mockRejectedValueOnce(new Error("Offline"));
  fireEvent.click(submit);
  await screen.findByRole("alert");
  cases = [{ ...hidden, status: "pending", reason: "My private appeal", appealed_at: wallet.time }];
  fireEvent.click(submit);
  expect(await screen.findByText("申诉待复核")).toBeVisible();
  expect(api.post.mock.calls[0]).toEqual(api.post.mock.calls[1]);
  expect(api.post.mock.calls[0][0]).toBe(social + "/cases/3/appeal");
  expect(api.post.mock.calls[0][1]).toEqual({ reason: "My private appeal", request_id: expect.any(String) });
  expect(screen.queryByRole("button", { name: "提交申诉" })).toBeNull();
  click("我的举报");
  expect(await screen.findByText(/Own report/)).toBeVisible();
  expect(document.body).not.toHaveTextContent(post.text);
  expect(document.body).not.toHaveTextContent("My private appeal");
  expect(document.body).not.toHaveTextContent(author);
});

it("withdraws hidden content by item number without confusing it with the case", async () => {
  open("/social?tab=cases");
  await screen.findByText(post.text);
  click("撤回");
  cases = [{ ...hidden, withdrawn: true }];
  click("确认 · 撤回内容");
  expect(await screen.findByText("作者已撤回")).toBeVisible();
  expect(api.post.mock.calls[0][0]).toBe(social + "/items/24/withdraw");
  expect(screen.queryByRole("button", { name: "撤回" })).toBeNull();
});

it("prevents a reviewer from resolving their own original decision and confirms a second review", async () => {
  admin = true;
  const pending: Appeal = { ...hidden, status: "pending", reason: "Private appeal", appealed_at: wallet.time,
    notes: "Staff decision", can_review: false };
  cases = [pending];
  open("/social?tab=appeals");
  await screen.findByText(/另一位审核员/);
  expect(screen.queryByRole("button", { name: "解除隐藏" })).toBeNull();
  cases = [{ ...pending, can_review: true }];
  await client.invalidateQueries();
  fireEvent.click(await screen.findByRole("button", { name: "解除隐藏" }));
  change("复核答复", "Details are sufficient");
  const submit = screen.getByRole("button", { name: "确认 · 解除隐藏" });
  expect(submit).toBeDisabled();
  change("管理员密码", "practice-review");
  cases = [];
  fireEvent.click(submit);
  expect(await screen.findByText("暂无申诉")).toBeVisible();
  expect(api.post.mock.calls[0][0]).toBe(social + "/appeals/3/resolve");
  expect(api.post.mock.calls[0][1]).toEqual({ action: "restore", reason: "Details are sufficient",
    password: "practice-review", request_id: expect.any(String) });
  expect(JSON.stringify(client.getQueryCache().getAll().map(q => q.state.data))).not.toContain("practice-review");
});

it("keeps private data and moderation out of the participant view and paginates by cursor", async () => {
  open("/social?tab=reports");
  expect(await screen.findByText(post.text)).toBeVisible();
  expect(document.querySelector(".social-body img")).toBeNull();
  expect(document.body).not.toHaveTextContent(wallet.user.email);
  expect(screen.queryByText("社区举报")).toBeNull();
  expect(api.get.mock.calls.some(([path]) => path.endsWith("/reports"))).toBe(false);
  click("下一页");
  expect(await screen.findByText("Older post")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(social + "/posts", expect.objectContaining({
    params: expect.objectContaining({ before: 24, view: "all" }),
  }));
  click("上一页");
  await screen.findByText(post.text);
  fireEvent.click(screen.getByRole("link", { name: author }));
  expect(await screen.findByText("还没有在动态中分享公开策略。")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(social + "/posts", expect.objectContaining({
    params: expect.objectContaining({ author }),
  }));
});

it("only attaches a running publication the owner selected, renews consent and reuses the request id on retry", async () => {
  open("/social?strategy=" + listing);
  const modal = within(await screen.findByRole("dialog"));
  expect(modal.getByRole("combobox")).toHaveValue(listing);
  expect(modal.getAllByRole("option")).toHaveLength(2);
  expect(modal.queryByText(/StillPrivate|OtherUser/)).toBeNull();
  const submit = modal.getByRole("button", { name: "发布动态" });
  change("动态内容", "  Discussing practice trades.  ");
  expect(submit).toBeDisabled();
  fireEvent.click(modal.getByRole("checkbox"));
  expect(submit).toBeEnabled();
  fireEvent.change(modal.getByRole("combobox"), { target: { value: "" } });
  expect(submit).toBeDisabled();
  fireEvent.change(modal.getByRole("combobox"), { target: { value: listing } });
  fireEvent.click(modal.getByRole("checkbox"));
  api.post.mockRejectedValueOnce(new Error("Offline"));
  fireEvent.click(submit);
  await modal.findByRole("alert");
  fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[0]).toEqual(api.post.mock.calls[1]);
  expect(api.post.mock.calls[0][1]).toEqual({
    publication_id: listing, consent: true, text: "Discussing practice trades.", request_id: expect.any(String),
  });
});

it("does not silently downgrade a withdrawn or unknown attachment to a public text post", async () => {
  open("/social?strategy=foreign");
  expect(await screen.findByRole("alert")).toHaveTextContent("撤回");
  change("动态内容", "This attachment is no longer valid");
  fireEvent.click(screen.getByRole("checkbox"));
  expect(screen.getByRole("button", { name: "发布动态" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("saves privately, then removes withdrawn posts and threads from the saved list", async () => {
  open();
  await screen.findByText(post.text);
  click(/评论 0/);
  await screen.findByText("暂无评论");
  click("写评论");
  change("评论内容", "How did you test it?");
  expect(screen.getByRole("button", { name: "发布评论" })).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox"));
  click("发布评论");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.post.mock.calls[0][0]).toBe(social + "/posts/24/comments");
  expect(api.post.mock.calls[0][1]).toMatchObject({ text: "How did you test it?", consent: true });
  items = [{ ...post, saved: true }];
  click("收藏");
  await screen.findByRole("button", { name: "已收藏" });
  expect(api.post.mock.calls[1][1]).toEqual({ saved: true, request_id: expect.any(String) });
  click("我的收藏");
  await screen.findByText(post.text);
  items = [];
  click("刷新");
  expect(await screen.findByText("暂无收藏")).toBeVisible();
  expect(screen.queryByText(post.text)).toBeNull();
});

it("requires confirmation to withdraw one's own content and offers no self-report", async () => {
  items = [{ ...post, author: me, mine: true }];
  open("/social?tab=mine");
  await screen.findByText(post.text);
  expect(screen.queryByRole("button", { name: "举报" })).toBeNull();
  click("撤回");
  expect(api.post).not.toHaveBeenCalled();
  items = [];
  click("确认 · 撤回内容");
  expect(await screen.findByText("暂无动态")).toBeVisible();
  expect(api.post.mock.calls[0][0]).toBe(social + "/items/24/withdraw");
});

it("requires a reason and fresh admin password to dismiss a report, and never caches the password", async () => {
  admin = true;
  open("/social?tab=reports");
  await screen.findByText(post.text);
  click("驳回举报");
  const submit = screen.getByRole("button", { name: "确认 · 驳回举报" });
  change("处理原因", "ok");
  change("管理员密码", "fresh-password");
  expect(submit).toBeDisabled();
  change("处理原因", "No violation found");
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "incorrect_password" } } } });
  fireEvent.click(submit);
  expect(await screen.findByRole("alert")).toHaveTextContent("密码");
  expect(screen.getByLabelText("管理员密码")).toHaveValue("");
  change("管理员密码", "correct-password");
  reports = [];
  fireEvent.click(submit);
  expect(await screen.findByText("暂无举报")).toBeVisible();
  expect(api.post.mock.calls[1][0]).toBe(social + "/reports/3/resolve");
  expect(api.post.mock.calls[1][1]).toEqual({
    request_id: api.post.mock.calls[0][1].request_id, action: "dismiss", reason: "No violation found", password: "correct-password",
  });
  expect(JSON.stringify(client.getQueryCache().getAll().map(q => q.state.data))).not.toContain("correct-password");
});
