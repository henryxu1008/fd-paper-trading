import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../store/auth";
import { wallet } from "./fixtures.testdata";
import { portalKey, type Portal, type Publication } from "./portal";
import Admin from "./Admin";
import Activities from "./Activities";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, portfolio: wallet }) }));
vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" }, createChart: () => ({
    remove: vi.fn(), addHistogramSeries: () => ({ setData: vi.fn() }), timeScale: () => ({ fitContent: vi.fn() }),
  }),
}));

const oldDialog = HTMLDialogElement.prototype.showModal;
const item: Publication = {
  kind: "activity", id: 7, title: "BTC meetup", body: "Mock <span>terms</span>", revision: 4,
  start: wallet.time - 60, end: wallet.time + 3600, published: true, joined: false, participants: 3,
};
const stats = { registrations: 2, fills: 3, traders: 1, participants: 2, fees: "0.42" };
let client: QueryClient;
let portal: Portal;

function open(activities = false) {
  render(<QueryClientProvider client={client}>
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      {activities ? <Activities /> : <Admin />}
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  useAuth.getState().setToken("operator");
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  portal = {
    role: "operator", permissions: ["operations", "analytics"], now: wallet.time,
    settings: { enrollment_open: false, claims_open: false, revision: 3 },
    announcements_before: null, activities_before: null,
    announcements: [{ ...item, id: 9, kind: "announcement", title: "News" }], activities: [item],
  };
  api.get.mockImplementation(async path => {
    if (path.endsWith("/portal")) return { data: portal };
    if (path.endsWith("/community/content")) return { data: { items: [{ ...item, id: 6, title: "ETH meetup" }], before: null } };
    if (path.endsWith("/content")) return { data: { items: [item], before: null, now: wallet.time } };
    if (path.endsWith("/analytics")) return { data: {
      daily: [{ day: wallet.time, ...stats }], totals: stats, days: 7, start: wallet.time, as_of: wallet.time,
    } };
    if (path.endsWith("/community")) return { data: {
      tasks: [{ id: "first_fill", goal: 1, available: true, reward: "5", claimed: false }], days: 1,
    } };
    if (path.endsWith("/contest")) return { data: {
      week: wallet.time, end: wallet.time + 604800, participants: 0, leaders: [], mine: null,
    } };
    throw new Error("Unexpected " + path);
  });
  api.post.mockResolvedValue({ data: {} });
});

afterEach(() => {
  cleanup();
  useAuth.getState().logout();
  client.clear();
  HTMLDialogElement.prototype.showModal = oldDialog;
  vi.resetAllMocks();
});

it("allows only the assigned workspace without fetching user records", async () => {
  portal = { ...portal, role: "moderator", permissions: ["moderation"] };
  open();
  expect(await screen.findByRole("link", { name: "社区举报" })).toHaveAttribute("href", "/social?tab=reports");
  expect(screen.queryByText("客服工作台")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  portal = { ...portal, role: "member", permissions: [] };
  await act(async () => client.invalidateQueries({ queryKey: portalKey(wallet.user.id) }));
  expect(await screen.findByRole("alert")).toHaveTextContent("仅管理员");
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

it("scopes analytics exports to the current permission and clears failed refreshes", async () => {
  open();
  fireEvent.click(await screen.findByRole("button", { name: "经营分析" }));
  expect(await screen.findByRole("img", { name: "成交次数" })).toBeVisible();
  expect(screen.queryByText("用户管理")).not.toBeInTheDocument();
  expect(screen.queryByText("导出 CSV")).not.toBeInTheDocument();
  portal = { ...portal, role: "analyst", permissions: ["analytics", "analytics_export"] };
  await act(async () => client.invalidateQueries({ queryKey: portalKey(wallet.user.id) }));
  expect(await screen.findByText("导出 CSV")).toBeVisible();
  expect(screen.queryByText("活动与公告")).not.toBeInTheDocument();
  api.get.mockRejectedValueOnce(new Error("revoked"));
  await act(async () => client.invalidateQueries({ queryKey: portalKey(wallet.user.id) }));
  await waitFor(() => expect(screen.queryByRole("table")).not.toBeInTheDocument());
});

it("freezes an enrolled event and retries only the exact publication edit on a lost response", async () => {
  api.post.mockRejectedValueOnce(new Error("timeout"));
  open();
  fireEvent.click(await screen.findByText("编辑"));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByLabelText("标题")).toBeDisabled();
  expect(dialog.getByLabelText("正文")).toBeDisabled();
  const publish = dialog.getByRole("checkbox");
  fireEvent.click(publish);
  fireEvent.change(dialog.getByLabelText("操作原因"), { target: { value: "End event" } });
  const confirm = (value: string) => {
    fireEvent.change(dialog.getByLabelText("当前密码"), { target: { value } });
    fireEvent.click(dialog.getByText("确认操作"));
  };
  confirm("first-secret");
  await dialog.findByRole("alert");
  expect(publish).toBeDisabled();
  expect(dialog.getByLabelText("当前密码")).toHaveValue("");
  confirm("retry-secret");
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(api.post).toHaveBeenCalledTimes(2);
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/exchange/admin/content/7");
  expect(body).toMatchObject({ revision: 4, start: item.start, end: item.end, published: false, reason: "End event" });
  expect(api.post.mock.calls[1][1]).toEqual({ ...body, password: "retry-secret" });
  expect(client.getMutationCache().getAll()).toHaveLength(0);
});

it("submits settings with the revision that was displayed when the dialog opened", async () => {
  open();
  fireEvent.click(await screen.findByText("运营配置"));
  const dialog = within(screen.getByRole("dialog"));
  const confirm = dialog.getByText("确认操作");
  expect(confirm).toBeDisabled();
  fireEvent.click(dialog.getByLabelText("周赛报名"));
  fireEvent.change(dialog.getByLabelText("操作原因"), { target: { value: "Start contest" } });
  fireEvent.change(dialog.getByLabelText("当前密码"), { target: { value: "secret" } });
  portal = { ...portal, settings: { ...portal.settings, revision: 4, claims_open: true } };
  await act(async () => client.invalidateQueries({ queryKey: portalKey(wallet.user.id) }));
  fireEvent.click(confirm);
  expect(api.post).toHaveBeenCalledWith("/exchange/admin/settings", expect.objectContaining({
    revision: 3, claims_open: false, enrollment_open: true,
  }), expect.anything());
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

it("shows announcements as text and respects paused claims and contest entry independently of events", async () => {
  portal = { ...portal, role: "member", permissions: [] };
  open(true);
  fireEvent.click(await screen.findByText("News"));
  expect(screen.getAllByText(item.body)).toHaveLength(2);
  expect(await screen.findByText("领取奖励")).toBeDisabled();
  expect(await screen.findByText("报名参赛")).toBeDisabled();
  fireEvent.click(screen.getByText("报名活动"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/exchange/community/activities/7/join",
    { request_id: expect.any(String), revision: 4 }, expect.anything()));
});

it("pages through scheduled events independently of the announcement cursor", async () => {
  portal = { ...portal, activities_before: 7 };
  open(true);
  fireEvent.click(await screen.findByText("下一页"));
  expect(await screen.findByText("ETH meetup")).toBeVisible();
  expect(screen.getByText("News")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/exchange/community/content",
    expect.objectContaining({ params: { kind: "activity", before: 7 } }));
  fireEvent.click(screen.getByText("上一页"));
  expect(screen.getByText("BTC meetup")).toBeVisible();
});
