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

function reportData() {
  const fills_by_kind = [
    { kind: "BUY", fills: 1, fees: "0.10000001", traders: 1, missing_fees: 0 },
    { kind: "SELL", fills: 2, fees: "0.31999999", traders: 1, missing_fees: 1 },
  ];
  const totals = { ...stats, active: 2, logins: 2, orders: 2, filled_orders: 1, first_traders: 1,
    returning_traders: 0, strategy_users: 0, strategy_starts: 0, missing_fees: 1 };
  return { days: 7, as_of: wallet.time, start: wallet.time - 1000, snapshot: "a".repeat(64), totals, fills_by_kind,
    daily: [{ day: wallet.time, ...totals, fills_by_kind }] };
}

it("reconciles exact fee values, separates activity from fills and binds exports to the visible snapshot", async () => {
  portal = { ...portal, role: "analyst", permissions: ["analytics", "analytics_export"] };
  const report = reportData();
  api.get.mockImplementation(async path => {
    if (path.endsWith(".csv")) throw { isAxiosError: true, response: { status: 409 } };
    return { data: path.endsWith("/portal") ? portal : report };
  });
  open();
  fireEvent.click(await screen.findByText("用户行为"));
  expect(screen.getByRole("button", { name: /再次成交账户/ })).toHaveTextContent("0");
  fireEvent.click(screen.getByText("委托与策略"));
  expect(screen.getByRole("button", { name: /有成交的委托/ })).toHaveTextContent("1");
  expect(screen.getByText(/手续费仅合计有记录/)).toBeVisible();
  fireEvent.click(screen.getByText("笔数和费用合计一致"));
  expect(screen.getByText("BUY")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("报表记录已变化");
  expect(api.get).toHaveBeenCalledWith("/exchange/admin/analytics.csv", expect.objectContaining({
    params: { days: 7, as_of: wallet.time, snapshot: report.snapshot },
  }));
});

it("will not download aggregates with a mismatched ledger breakdown", async () => {
  portal = { ...portal, role: "analyst", permissions: ["analytics", "analytics_export"] };
  const report = reportData();
  report.daily[0].fills++;
  api.get.mockImplementation(async path => ({ data: path.endsWith("/portal") ? portal : report }));
  open();
  expect(await screen.findByRole("alert")).toHaveTextContent("汇总与明细不符");
  expect(screen.getByRole("button", { name: "导出 CSV" })).toBeDisabled();
});

function monitor() {
  return {
    time: wallet.time, source: "local_synthetic", worker: { status: "ok", last: null, failures: 0 }, counts: {}, quotes: {},
    platform: { jobs: {}, alerts: ["settlement"], compute: {}, cache: {} },
    incidents: [{ code: "settlement", observable: true, active: true, status: "open", next: "acknowledge",
      revision: 0, actor: null, reason: null, updated_at: null }],
    quality: { sampled: 1, ok: 1, errors: 0, rejected: 0, cancelled: 0, p95_ms: 12, truncated: true,
      items: [{ id: "a", trace: "b".repeat(32), result: "ok", operation: "GET /portfolio", at: wallet.time, duration_ms: 12 }] },
  };
}

it("keeps quality rows fixed while inspecting them and denies incident actions and metrics to viewers", async () => {
  portal = { ...portal, role: "auditor", permissions: ["runtime"] };
  let data = monitor();
  api.get.mockImplementation(async path => ({ data: path.endsWith("/portal") ? portal : data }));
  open();
  fireEvent.click(await screen.findByRole("button", { name: /核对请求样本/ }));
  const quality = within(screen.getByRole("region", { name: "服务质量" }));
  expect(quality.getByText("GET /portfolio")).toBeVisible();
  expect(screen.queryByText("确认告警")).toBeNull();
  expect(screen.queryByText("导出指标")).toBeNull();
  data = { ...data, incidents: [], quality: { ...data.quality, items: [], sampled: 0, ok: 0 } };
  await act(async () => client.invalidateQueries({ queryKey: ["exchange", "portfolio", "admin"] }));
  // Wait for the surrounding dashboard to render the next poll before
  // checking that the open sample still belongs to the previous poll.
  await screen.findByText("没有待处理的异常");
  expect(quality.getByText("GET /portfolio")).toBeVisible();
  fireEvent.click(quality.getByRole("button", { name: /核对请求样本/ }));
  expect(await quality.findByText("暂无可核对的请求样本")).toBeVisible();
});

it("invalidates stale incident approvals and sends the exact current revision with password confirmation", async () => {
  portal = { ...portal, role: "admin", permissions: ["runtime", "incident_manage", "metrics_export"] };
  let data = monitor();
  api.get.mockImplementation(async path => ({ data: path.endsWith("/portal") ? portal : data }));
  open();
  fireEvent.click(await screen.findByRole("button", { name: "确认告警" }));
  data = { ...data, incidents: [{ ...data.incidents[0], revision: 8, status: "acknowledged", next: "handle" }] };
  await act(async () => client.invalidateQueries({ queryKey: ["exchange", "portfolio", "admin"] }));
  expect(await screen.findByText(/告警已更新/)).toBeVisible();
  expect(screen.getByRole("button", { name: "确认操作" })).toBeDisabled();
  fireEvent(screen.getByRole("dialog"), new Event("close"));
  fireEvent.click(screen.getByRole("button", { name: "记录处置" }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText("操作原因"), { target: { value: "reviewed worker logs" } });
  fireEvent.change(dialog.getByLabelText(/密码/), { target: { value: "test-only" } });
  fireEvent.click(dialog.getByRole("button", { name: "确认操作" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual(["/exchange/admin/incidents", {
    code: "settlement", operation: "handle", revision: 8, request_id: expect.any(String),
    password: "test-only", reason: "reviewed worker logs",
  }]);
  expect(client.getMutationCache().getAll()).toHaveLength(0);
});

it("discards a metrics export when the interactive session changes before completion", async () => {
  portal = { ...portal, role: "auditor", permissions: ["runtime", "metrics_export"] };
  const save = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  let resolve!: (value: { data: Blob }) => void;
  const create = vi.fn().mockReturnValue("blob:local");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = create; });
  try {
    api.get.mockImplementation(async path => {
      if (path.endsWith("/metrics")) return new Promise(done => { resolve = done; });
      return { data: path.endsWith("/portal") ? portal : monitor() };
    });
    open();
    fireEvent.click(await screen.findByRole("button", { name: "导出指标" }));
    await waitFor(() => expect(resolve).toBeTypeOf("function"));
    act(() => useAuth.getState().setToken("other"));
    await act(async () => resolve({ data: new Blob(["test"]) }));
    expect(create).not.toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
  } finally {
    save.mockRestore();
    vi.unstubAllGlobals();
  }
});

it("keeps device and emulator evidence distinct and allows only a completed capacity export", async () => {
  portal = { ...portal, role: "auditor", permissions: ["runtime", "metrics_export"] };
  const order_window = { state: "measuring", seconds: 30, requests: 9, inflight: 2, concurrency: 4,
    errors: 0, replays: 1, p95_ms: 250 };
  const acceptance = { scope: "matched", complete: false, decision: "hold", checks: [
    { id: "device", status: "failed", measured_at: 1800000000, measures: { talkback_runs: 0, missed: 2 } },
    { id: "restore", status: "invalid" },
  ], emulator: { id: "device", status: "passed" } };
  api.get.mockImplementation(async path => ({ data: path.endsWith("/portal") ? portal
    : { ...monitor(), order_window: { ...order_window }, acceptance } }));
  open();
  const download = await screen.findByRole("button", { name: "导出容量记录" });
  expect(download).toBeDisabled();
  expect(screen.getByText(/采样含错误或重放/)).toBeVisible();
  fireEvent.click(screen.getByText(/发布验收/, { selector: "summary" }));
  expect(screen.getByText(/虚拟设备记录/)).toBeVisible();
  fireEvent.click(screen.getByText(/真机验收/, { selector: "summary" }));
  expect(screen.getByText("TalkBack 读屏测试")).toBeVisible();
  order_window.state = "finished";
  order_window.inflight = 0;
  await act(async () => client.invalidateQueries({ queryKey: ["exchange", "portfolio", "admin"] }));
  await waitFor(() => expect(download).toBeEnabled());
  api.get.mockRejectedValueOnce(new Error("access changed"));
  fireEvent.click(download);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/exchange/admin/capacity.json", { responseType: "blob" }));
  expect(api.post).not.toHaveBeenCalled();
});
