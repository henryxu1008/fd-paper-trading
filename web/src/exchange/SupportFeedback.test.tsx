import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import { TrialProvider } from "./TrialProvider";
import Support from "./Support";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const account = vi.hoisted(() => ({ admin: false }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true,
  portfolio: { ...wallet, user: { ...wallet.user, is_admin: account.admin } } }) }));

const support = "/exchange/support";
const thread = support + "/12";
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
const ticket = {
  id: 12, title: "找不到我的订单", category: "bug", state: "open", assigned: false, mine: false,
  created: 50, due_at: 86450, first_response_at: null, resolved_at: null, closed_at: null, rating: null,
  overdue: true, updated: 50, more: false,
};
const messages = [{ id: 1, staff: false, text: "哪里查看历史订单？", kind: "message", time: 50 }];
const agent = { id: "e114a696-ee76-4609-99c8-48a558d99b99", email: "agent@example.com" };

function CurrentPath() {
  const { pathname, search } = useLocation();
  return <span data-testid="currentPath">{pathname + search}</span>;
}

function desk(role: "support" | "admin" | "member", url = "/support?staff=1") {
  const staff = role !== "member";
  const model = { revoked: false, privileged: role === "admin", assigned: false, updated: {} as object };
  account.admin = model.privileged;
  api.get.mockImplementation(async path => {
    if (path === "/auth/trial") return { data: { enabled: true } };
    if (path === "/exchange/community/portal") return { data: { role, permissions: staff ? ["support"] : [] } };
    const delegated = role === "support";
    const row = { ...ticket, assigned: model.assigned, mine: delegated && model.assigned,
      title: delegated && !model.assigned ? "" : ticket.title, ...staff && { batch: "alpha" },
      ...model.privileged && { assignee_id: model.assigned ? agent.id : null } };
    if (path === support) return { data: {
      items: model.revoked ? [] : [row], more: false, batches: ["alpha", "beta"], agents: [agent],
    } };
    if (path === thread) {
      if (model.revoked) throw { response: { data: { error: { code: "not_found" } }, status: 404 } };
      return { data: { ...row, messages, ...model.updated } };
    }
    throw new Error(path);
  });
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[url]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <TrialProvider><CurrentPath /><Support /></TrialProvider>
    </MemoryRouter>
  </QueryClientProvider>);
  return model;
}

afterEach(() => {
  cleanup();
  client.clear();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

it("opens the feedback composer directly, preserves the retry ID and closes with a score", async () => {
  const model = desk("member", "/support?feedback=1");
  const category = await screen.findByLabelText("问题分类");
  expect(within(category).getAllByRole("option")).toHaveLength(7);
  expect(screen.queryByLabelText("试用批次")).toBeNull();
  const solution = { ...ticket, assigned: true, state: "resolved", first_response_at: 90, resolved_at: 92,
    overdue: false, messages: [...messages, { id: 2, staff: true, kind: "followup", time: 95, text: "确认一下进展" }] };
  api.post.mockRejectedValueOnce(new Error("lost response")).mockImplementationOnce(async () => {
    model.updated = solution;
    return { data: solution };
  });
  fireEvent.change(category, { target: { value: "suggestion" } });
  fireEvent.change(screen.getByLabelText("工单标题"), { target: { value: ticket.title } });
  fireEvent.change(screen.getByLabelText("问题描述"), { target: { value: messages[0].text } });
  const submit = screen.getByRole("button", { name: "提交工单" });
  fireEvent.click(submit);
  await screen.findByRole("alert");
  fireEvent.click(submit);
  await screen.findByRole("log");
  await waitFor(() => expect(screen.getByTestId("currentPath")).toHaveTextContent("/support?ticket=12"));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  expect(api.post.mock.calls[1][1]).toEqual({ title: ticket.title, text: messages[0].text,
    category: "suggestion", request_id: expect.any(String) });
  expect(screen.getByRole("log")).toHaveTextContent("回访");
  api.post.mockResolvedValueOnce({ data: { ...solution, rating: 4, state: "closed", closed_at: 100,
    messages: [{ id: 3, staff: false, kind: "rating", rating: 4, time: 100, text: "" }] } });
  fireEvent.change(screen.getByRole("combobox", { name: "评分" }), { target: { value: "4" } });
  fireEvent.click(screen.getByRole("button", { name: "评价并关闭" }));
  await waitFor(() => expect(screen.getByRole("log")).toHaveTextContent("已评价"));
  expect(api.post.mock.calls[2][1]).toEqual({ action: "rate", rating: 4, request_id: expect.any(String) });
  expect(screen.queryByRole("combobox", { name: "评分" })).toBeNull();
  expect(screen.queryByLabelText("回复内容")).toBeNull();
});

it("filters by batch and category, allows admins to assign and withdraw without discarding the draft", async () => {
  const model = desk("admin");
  await screen.findByRole("option", { name: "alpha" });
  fireEvent.change(screen.getByLabelText("试用批次"), { target: { value: "alpha" } });
  fireEvent.change(screen.getByLabelText("筛选反馈分类"), { target: { value: "bug" } });
  fireEvent.click(await screen.findByText(ticket.title));
  expect(api.get).toHaveBeenCalledWith(support, expect.objectContaining({
    params: expect.objectContaining({ batch: "alpha", category: "bug", staff: true }),
  }));
  await screen.findByRole("log");
  fireEvent.change(screen.getByLabelText("回复内容"), { target: { value: "回复草稿" } });
  fireEvent.change(screen.getByLabelText("选择客服"), { target: { value: agent.id } });
  api.post.mockImplementation(async (_, { action }) => {
    model.assigned = action === "assign";
    return { data: { ...ticket, assigned: model.assigned, assignee_id: model.assigned ? agent.id : null, messages: [] } };
  });
  fireEvent.click(screen.getByRole("button", { name: "分派" }));
  const withdraw = await screen.findByRole("button", { name: "收回工单" });
  expect(api.post.mock.calls[0][1]).toEqual({ request_id: expect.any(String), action: "assign", assignee_id: agent.id });
  fireEvent.click(withdraw);
  await waitFor(() => expect(screen.queryByText("收回工单")).toBeNull());
  expect(api.post.mock.calls[1][1]).toEqual({ request_id: expect.any(String), action: "unassign" });
  expect(screen.getByLabelText("回复内容")).toHaveValue("回复草稿");
});

it("claims before fetching contents and hides cached details as soon as the agent loses access", async () => {
  const model = desk("support");
  const claim = await screen.findByRole("button", { name: /接单并查看/ });
  expect(screen.queryByText(ticket.title)).toBeNull();
  expect(api.get.mock.calls.some(([path]) => path === thread)).toBe(false);
  expect(claim).toHaveTextContent("首响超时");
  api.post.mockImplementationOnce(async () => {
    model.assigned = true;
    return { data: { ...ticket, mine: true, assigned: true, messages } };
  });
  fireEvent.click(claim);
  await screen.findByText(messages[0].text);
  expect(api.post.mock.calls[0][1]).toEqual({ action: "assign", request_id: expect.any(String) });
  expect(screen.queryByLabelText("选择客服")).toBeNull();
  expect(screen.queryByText("收回工单")).toBeNull();
  model.revoked = true;
  // Reassignment is detected on detail polling before the next list poll.
  await act(() => client.refetchQueries({ queryKey: ["exchange", "portfolio", "support", wallet.user.id, true, "trial", false, 12] }));
  await screen.findByRole("alert");
  expect(screen.queryByText(messages[0].text)).toBeNull();
  expect(screen.queryByText(ticket.title)).toBeNull();
  expect(screen.queryByRole("log")).toBeNull();
});
