import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Link, MemoryRouter } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import { endpoint, venueError, type Account, type Overview, type Plan } from "./venueModel";
import { translate } from "./language";
import Venues from "./Venues";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
const downloadBlob = vi.hoisted(() => vi.fn());
vi.mock("./CsvButton", async importOriginal => ({ ...await importOriginal<typeof import("./CsvButton")>(), downloadBlob }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, portfolio: wallet }) }));

let account: Account;
let state: Overview;
let cache: QueryClient;
const showModal = HTMLDialogElement.prototype.showModal;
const code = "test-only-credential";
const request = { current_password: code, confirmation: "LIVE primary", review_id: "a".repeat(64) };
const source = { id: "source-1", kind: "strategy", symbol: "BTCUSDT", name: "Fixture",
  source_release: "b5b5b9f6-faf3-40bd-ab0f-4193f5c39a97", version: 2 } as const;
const plan: Plan = { id: "plan-1", source_id: source.id, symbol: source.symbol, kind: source.kind,
  status: "active", used: "10", budget: "50" };
const path = endpoint + "/primary/";
beforeEach(() => {
  cache = new QueryClient();
  account = {
    id: "primary", review_id: request.review_id, venue: "okx", writable: true, can_write: true, armed: true, halted: false, rehearsed: true,
    max_order: "100", max_daily: "400", max_leverage: 3, allow_swap: true, allow_auto: true,
    synced_at: 1800000000, complete: true, matched: true, total_usdt: "300",
    balances: [{ asset: "USDT", free: "180", locked: "120", total: "300", price: "1" }],
    positions: [{ symbol: "BTCUSDT", side: "LONG", quantity: "2", mark_price: "50000", notional: "100",
      leverage: "2", margin_mode: "isolated", liquidation_price: "20000", margin_ratio: "4" }],
    instruments: [
      { product: "spot", symbol: "BTCUSDT", contract_size: "1", leverage: "1", position_mode: "net",
        margin_mode: "cash", mark_price: "50000", tick: "0.1", step: "0.001", minimum: "0.001" },
      { product: "swap", symbol: "BTCUSDT", contract_size: "0.001", leverage: "2", position_mode: "net",
        margin_mode: "isolated", mark_price: "50000", tick: "1", step: "1", minimum: "1" },
    ],
    unpriced: [], changes: [], orders: [], plans: [], events: [], audit: [],
  };
  state = { owner_id: wallet.user.id, accounts: [account], total_usdt: "300", public_quotes: true,
    sources: [source], checks: [{ id: "device", passed: false }, { id: "backup", passed: true }] };
  api.get.mockImplementation(async () => ({ data: structuredClone(state) }));
  api.post.mockResolvedValue({ data: { ok: true } });
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
});
afterEach(() => {
  cleanup();
  cache.clear();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.resetAllMocks();
});

async function show(route = "/venues") {
  render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={[route]}
    future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <Link to="/venues?account=primary&tab=orders&instrument=swap-BTCUSDT-isolated">Swap ticket</Link>
    <Venues />
  </MemoryRouter></QueryClientProvider>);
  await screen.findByText("真实资金");
}
const button = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => fireEvent.click(button(name));
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const confirm = async (phrase?: string) => {
  const dialog = within(screen.getByRole("dialog"));
  type("当前密码", code);
  if (phrase) type(/手动输入/, phrase);
  else expect(dialog.queryByLabelText(/手动输入/)).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: /核对后确认/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
};
function tripped(): NonNullable<Overview["risk"]> {
  return { limits: { max_gross: "1000", max_pending: "400", max_orders: 4, max_daily: "400",
    max_auto: "250", max_drawdown_pct: "10" }, circuit: "drawdown", reasons: ["circuit", "drawdown"],
    review_id: "b".repeat(64), accounts: 1, since: 1799000000, failures: 0, capacity: "400", peak: "300",
    equity: "255", drawdown_pct: "15", spot: "0", swaps: "100", pending: "0", orders: 0, daily: "50",
    auto: "20", allocated: "30", manual_room: "0", gross: "100", symbols: { BTC: "100" } };
}

it("explains a paused grant with the recorded risk evidence without resuming the plan", async () => {
  const blocked = { at: 1800000000, reason: "risk", risks: ["recovery", "uncertain"] };
  account.plans = [{ ...plan, status: "paused", blocked }, { ...plan, id: "active", source_id: "other", blocked }];
  await show("/venues?tab=plans");
  expect(screen.getByText(/执行诊断 · .* UTC/)).toBeVisible();
  expect(screen.getByText(/还原核验未完成 · 存在未核验委托/)).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});

it.each(["venue_risk", "venue_limit"])("localizes only approved manual %s details", code => {
  const fields = [
    { field: "risk", code: "pending" }, { field: "risk", code: "order_count" },
    { field: "risk", code: "circuit" }, { field: "risk", code: "circuit" },
    { field: "other", code: "gross" }, { field: "risk", code: "transport_message" },
    { field: "risk", code: "clear" }, null,
  ];
  const err = { isAxiosError: true, response: { status: 409, data: { error: { code, fields } } } };
  const message = venueError(err, translate.zh);
  expect(message).toContain("未结金额上限 · 未结订单数上限 · 组合已熔断");
  expect(message.match(/组合已熔断/g)).toHaveLength(1);
  expect(message).not.toMatch(/总敞口|transport_message|组合检查通过/);
  expect(venueError(err, translate.en)).toContain("Open notional cap · Open order limit · Circuit breaker tripped");
  err.response.data.error.code = "venue_unsupported";
  expect(venueError(err, translate.zh)).not.toContain("组合已熔断");
});

it.each([true, false])("shows effective caps beside saved limits (server caps present: %s)", async useServer => {
  state.risk = { ...tripped(), auto: "50", capacity: "50", equity_ready: false,
    effective_limits: useServer ? { max_daily: "50", max_auto: "50", max_pending: "400" } : undefined };
  await show("/venues?tab=risk");
  for (const name of ["今日累计委托", "自动计划今日已用"]) {
    expect(screen.getByRole("progressbar", { name })).toHaveAttribute("value", "100");
  }
  expect(screen.getAllByText("50 / 50")).toHaveLength(2);
  expect(screen.getByText("配置上限 · 400 USDT")).toBeVisible();
  expect(screen.getByText("配置上限 · 250 USDT")).toBeVisible();
  expect(screen.getByText("0 / 400")).toBeVisible();
  expect(screen.queryByRole("progressbar", { name: "当前回撤" })).toBeNull();
  expect(screen.getByText("当前回撤", { selector: "dt" }).parentElement).toHaveTextContent("—");
  expect(button("复核并解除熔断")).toBeDisabled();
});

it("pins a portfolio reset to the reviewed set of synchronized accounts", async () => {
  state.risk = tripped();
  await show("/venues?tab=risk");
  expect(screen.getByText("组合已熔断")).toBeVisible();
  click("复核并解除熔断");
  expect(screen.getByRole("dialog")).toHaveTextContent("255 USDT");
  await confirm();
  expect(api.post).toHaveBeenCalledWith(endpoint + "/risk", { action: "reset",
    current_password: code, review_id: state.risk.review_id }, expect.anything());
});

it("withdraws consent when synchronized funds change during circuit review", async () => {
  state.risk = tripped();
  await show("/venues?tab=risk");
  click("复核并解除熔断");
  type("当前密码", code);
  cache.setQueryData(["exchange", "portfolio", "venues", wallet.user.id],
    { ...state, risk: { ...state.risk, equity: "250", review_id: "c".repeat(64) } });
  await waitFor(() => expect(button("核对后确认")).toBeDisabled());
  fireEvent.submit(screen.getByRole("dialog").querySelector("form")!);
  expect(api.post).not.toHaveBeenCalled();
});

it("requires a fresh review if a strategy switches while the owner is reauthorizing it", async () => {
  account.plans = [{ ...plan, status: "paused", source_release: "legacy" }];
  await show("/venues?tab=plans");
  expect(screen.getByText(/策略版本已变更/)).toBeVisible();
  click("恢复授权");
  expect(screen.getByRole("dialog")).toHaveTextContent("待授权的策略版本 · v2");
  type("当前密码", code);
  type(/手动输入/, request.confirmation);
  expect(button("核对后确认 · 恢复授权")).toBeEnabled();
  cache.setQueryData(["exchange", "portfolio", "venues", wallet.user.id],
    { ...state, sources: [{ ...source, version: 1, source_release: "new-generation" }] });
  await waitFor(() => expect(button("核对后确认 · 恢复授权")).toBeDisabled());
  expect(api.post).not.toHaveBeenCalled();
});

const ticket = () => {
  click("实盘委托");
  type("限价 (USDT)", "50000");
  type("数量 (BTC)", "0.001");
};

it("shows the local wizard and rotates away from a reviewed execution grant without canceling", async () => {
  state.managed = true;
  account.credential = { source: "system", status: "ready", expires_at: Math.floor(Date.now() / 1000) + 3600,
    trading_key: true, events: [{ action: "rotated", at: 1800000000 }] };
  await show();
  fireEvent.click(screen.getByText("连接向导"));
  expect(screen.getByText(/已读取 · 七日内到期/)).toBeVisible();
  expect(screen.getByText(/整组轮换/)).toBeVisible();
  expect(screen.getByText(/vault_cli/)).toHaveTextContent("--mode public --owner " + wallet.user.id);
  expect(screen.queryByRole("textbox")).toBeNull();
  click("撤回执行授权");
  expect(screen.getByText(/未结订单仍在交易所/)).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  await confirm();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(path + "disarm", {
    current_password: code, review_id: account.review_id,
  }, expect.anything());
});

it("shows revoked credentials and cannot initiate a sync against an inactive binding", async () => {
  state.managed = true;
  account.credential = { source: "system", status: "revoked", expires_at: null, trading_key: false, events: [] };
  account.can_write = account.writable = account.armed = false;
  await show();
  expect(screen.getByText("本机已撤销")).toBeVisible();
  expect(button("同步账户")).toBeDisabled();
  click("发布验收");
  expect(screen.queryByRole("button", { name: "核验密钥权限" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("identifies regional accounts and exposes the stream recovery state without writing", async () => {
  account.adapter = { site: "us", rest_host: "us.okx.com", environment: "live",
    spot_symbols: ["ETHUSDT"], products: ["spot"] };
  account.stream = { phase: "retrying", synced_at: 1800000000, updates: 7, reconnects: 2 };
  account.writable = false;
  await show();
  expect(await screen.findByText("私有推送 · 已断开，正在重连")).toBeVisible();
  expect(screen.getByText("更新 7 · 重连 2")).toBeVisible();
  expect(screen.getByRole("button", { name: /us.okx.com/ })).toBeVisible();
  expect(button("紧急停单")).toBeEnabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("keeps an unverified restore locked and shows scoped field results separately", async () => {
  account.armed = account.writable = false;
  account.recovery = { recovery_id: "hold", started_at: 1800000000, snapshot_revision: 2, pending: 1,
    orders_verified: false, funds_verified: false, can_confirm: false, missing_orders: 3 };
  state.acceptance = { scope: "matched", complete: false, blockers: ["restore", "retest", "hold", "plan", "batch"],
    emulator: { id: "device", status: "passed" }, decision: "hold",
    rollout: { state: "blocked", stages: [], next_percent: null },
    incidents: [{ check: "restore", at: 1799999000, disposition: "recovered", resolved_at: 1799999900 }], checks: [
    { id: "restore", status: "failed", measured_at: 1800000000, disposition: "pending",
      measures: { missing_entries: 13, gap_seconds: 17, controls_changed: 1, strategies_changed: 0, days_changed: 1, blocked_days: 2 } },
    { id: "peak", status: "expired" },
  ] };
  await show();
  expect(button("确认恢复核验")).toBeDisabled();
  expect(screen.getByText(/原库有记录、备份中缺失的订单 · 3/)).toBeVisible();
  click("发布验收");
  expect(screen.getByText("目标环境验收")).toBeVisible();
  expect(screen.getByText("仍需现场核验")).toBeVisible();
  expect(screen.getByText("请先完成现场验收")).toBeVisible();
  expect(screen.getByText(/处置后需要重新验收/)).toBeVisible();
  expect(screen.getByText(/请核对采样前批准的预算和版本/)).toBeVisible();
  expect(screen.getByText(/请核对测试批次和原始依据/)).toBeVisible();
  expect(screen.getByText(/虚拟设备记录/)).toBeVisible();
  fireEvent.click(screen.getByText(/处置记录/, { selector: "summary" }));
  expect(screen.getByText(/已恢复服务/)).toBeVisible();
  fireEvent.click(screen.getByText("备份还原", { selector: "summary" }));
  expect(screen.getByText("数据缺口 (s)")).toBeVisible();
  expect(screen.getByText("风控或授权变动")).toBeVisible();
  expect(screen.getByText("策略版本或决策变动")).toBeVisible();
  expect(screen.getByText("日结变动")).toBeVisible();
  expect(screen.getByText("阻断日结数")).toBeVisible();
  expect(screen.getByText("17")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});

it("reviews one missing reference with evidence without releasing the account", async () => {
  account.armed = account.writable = false;
  account.recovery = { recovery_id: "hold", started_at: 1800000000, snapshot_revision: 5, pending: 0,
    orders_verified: false, restored_orders_verified: true, funds_verified: true, can_confirm: false,
    missing_orders: 2, gap_requests: ["gap-a", "gap-b"], reviewed_gaps: 0 };
  await show();
  expect(button("确认恢复核验")).toBeDisabled();
  expect(screen.getByText("0 / 2")).toBeVisible();
  click("核销缺单 gap-b");
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.click(dialog.getByRole("checkbox"));
  fireEvent.change(dialog.getByRole("combobox"), { target: { value: "canceled" } });
  expect(dialog.getByRole("button", { name: /核对后确认/ })).toBeDisabled();
  fireEvent.change(dialog.getByLabelText("核销凭据编号"), { target: { value: "CASE-105" } });
  await confirm();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(endpoint + "/primary/recovery/gap",
    { current_password: code, review_id: account.review_id, recovery_id: "hold", snapshot_revision: 5, reviewed: true,
      request_id: "gap-b", outcome: "canceled", evidence_ref: "CASE-105" }, expect.anything());
});

it("requires a positive owner review and binds the restore to the displayed snapshot without arming", async () => {
  account.armed = account.writable = false;
  account.recovery = { recovery_id: "hold", started_at: 1800000000, snapshot_revision: 4, pending: 0,
    orders_verified: true, funds_verified: true, can_confirm: true };
  await show();
  click("确认恢复核验");
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByRole("button", { name: /核对后确认/ })).toBeDisabled();
  fireEvent.click(dialog.getByRole("checkbox"));
  await confirm();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(endpoint + "/primary/recovery",
    { current_password: code, review_id: account.review_id, recovery_id: "hold", snapshot_revision: 4, reviewed: true },
    expect.anything());
});

it("shows the rebind path and archives only the reviewed detached reader without a current account", async () => {
  state.accounts = [];
  const reader = { recovery_id: "782ac140", started_at: 1800000000, synced_at: 1799980000, alias: "previous",
    venue: "okx" as const, site: "global", pending: 0, missing_orders: 0, snapshot_revision: 8, can_archive: true };
  state.detached = [reader, { ...reader, recovery_id: "blocked", alias: null, can_archive: false,
    pending: 3, missing_orders: 2 }];
  await show();
  expect(screen.getByText(/OKX · global · previous/)).toBeVisible();
  expect(screen.getByText(/重新绑定同一 UID/)).toBeVisible();
  expect(screen.getByText("3", { selector: "dd" })).toBeVisible();
  expect(screen.getByText("2", { selector: "dd" })).toBeVisible();
  click("归档只读记录");
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByRole("button", { name: /核对后确认/ })).toBeDisabled();
  fireEvent.click(dialog.getByRole("checkbox"));
  await confirm();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(endpoint + "/recovery/archive", {
    current_password: code, recovery_id: reader.recovery_id, snapshot_revision: 8, reviewed: true,
  }, expect.anything());
  expect(JSON.stringify(cache.getQueryCache().getAll().map(q => q.state))).not.toContain(code);
});

it("invalidates a historical review if a new restore changes the evidence", async () => {
  const reader = { recovery_id: "older", started_at: 1800000000, synced_at: 1799980000, alias: "previous",
    venue: "okx" as const, site: "global", pending: 0, missing_orders: 0, snapshot_revision: 8, can_archive: true };
  state.detached = [reader];
  await show();
  click("归档只读记录");
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.click(dialog.getByRole("checkbox"));
  cache.setQueryData(["exchange", "portfolio", "venues", wallet.user.id],
    { ...state, detached: [{ ...reader, recovery_id: "newer" }] });
  await waitFor(() => expect(dialog.getByRole("button", { name: /核对后确认/ })).toBeDisabled());
  expect(api.post).not.toHaveBeenCalled();
});

it("shows verified history progress separately from a failed sync", async () => {
  account.catching_up = true;
  account.matched = account.writable = account.complete = false;
  account.changes = ["incomplete"];
  await show();
  expect(screen.getAllByText(/历史补账中/).length).toBeGreaterThan(0);
  expect(screen.queryByText("数据不完整")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("makes no mutations by default and keeps the release checks visible without an account", async () => {
  state.accounts = [];
  await show();
  expect(screen.getByText("还没有连接实盘账户")).toBeVisible();
  expect(screen.getByText("尚未验收")).toBeVisible();
  expect(screen.getByText("已核验")).toBeVisible();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("separates permission checks from live authorization and exports only the server report", async () => {
  account.can_write = account.armed = account.writable = false;
  account.max_daily = account.max_order = "0";
  account.checks = [{ id: "credentials", passed: true }, { id: "limits", passed: false },
    { id: "verified_keys", passed: false }];
  await show();
  click("发布验收");
  expect(screen.getByText("交易所权限核验")).toBeVisible();
  expect(screen.getByRole("link", { name: "前往测试账户验收" })).toHaveAttribute("href", "/connections?venue=okx");
  click("核验密钥权限");
  expect(api.post).not.toHaveBeenCalled();
  await confirm();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(endpoint + "/primary/check-keys",
    { current_password: code, review_id: account.review_id }, expect.anything());
  await waitFor(() => expect(button("导出脱敏验收记录")).toBeEnabled());
  const data = new Blob(["{}"]);
  api.get.mockResolvedValueOnce({ data });
  click("导出脱敏验收记录");
  await waitFor(() => expect(downloadBlob).toHaveBeenCalledWith(data, "release-7.5.json"));
  expect(api.get).toHaveBeenLastCalledWith(endpoint + "/release-report", expect.objectContaining({ responseType: "blob" }));
});

it("does not silently open a different account from a stale order-center link", async () => {
  await show("/venues?tab=orders&account=retired");
  expect(screen.getByRole("alert")).toHaveTextContent("原账户不可用");
  expect(screen.queryByRole("button", { name: "同步账户" })).toBeNull();
  expect(screen.queryByRole("button", { name: "紧急停单" })).toBeNull();
  expect(screen.queryByRole("button", { name: "核对实盘委托" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /OKX · primary/ }));
  expect(await screen.findByRole("button", { name: "同步账户" })).toBeEnabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("keeps the chosen account pinned when the directory changes in the background", async () => {
  await show();
  expect(button("紧急停单")).toBeEnabled();
  state.accounts = [{ ...account, id: "new-desk" }];
  click("刷新");
  expect(await screen.findByRole("alert")).toHaveTextContent("原账户不可用");
  expect(screen.queryByRole("button", { name: "紧急停单" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("separates accounts, incomplete valuations and margin alerts without granting execution rights", async () => {
  state.accounts.push({ ...account, id: "audit", venue: "binance", can_write: false, armed: false, writable: false,
    unpriced: ["TEST"], changes: ["balance_mismatch"], matched: false, positions: [] });
  account.positions[0].margin_ratio = "0.95";
  await show();
  expect(screen.getByRole("alert")).toHaveTextContent("保证金比率");
  fireEvent.click(screen.getByRole("button", { name: /Binance/ }));
  expect(screen.getByText("余额不一致")).toBeVisible();
  expect(screen.getByText(/未报价资产不计入估值/)).toHaveTextContent("TEST");
  expect(screen.queryByRole("button", { name: "启用实盘" })).toBeNull();
  click("同步账户");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(api.post).toHaveBeenCalledWith(endpoint + "/audit/sync", {}, { timeout: 110000 });
});

it("shows venue funding events, restoration warnings and account-level audit history", async () => {
  account.changes.push("restore_required");
  account.events.push({ id: "bill-1", kind: "funding", product: "swap", symbol: "BTCUSDT", at: 1800000000,
    price: null, quantity: null, side: null, status: "settled", fee: "-0.5", fee_asset: "USDT" });
  account.audit.push({ action: "plan_exit", at: 1800000000 });
  await show();
  expect(screen.getByText(/已恢复备份/)).toBeVisible();
  click("资金费与强平");
  expect(screen.getByText("-0.5 USDT")).toBeVisible();
  expect(screen.getByText("已结算")).toBeVisible();
  click("发布验收");
  expect(screen.getByText("退出计划")).toBeVisible();
});

it("requires an exact account challenge to arm and keeps the stop action independent of readiness", async () => {
  account.armed = false;
  await show();
  click("启用实盘");
  type("当前密码", code);
  type(/手动输入/, "LIVE different");
  expect(button("核对后确认 · 启用实盘")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  account.armed = true;
  account.writable = false;
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "arm", request, expect.anything());
  await waitFor(() => expect(button("紧急停单")).toBeEnabled());
  click("紧急停单");
  await confirm();
  expect(api.post).toHaveBeenLastCalledWith(path + "halt", { current_password: code }, expect.anything());
});

it("lets the user halt while a slow sync is still in flight", async () => {
  let finish!: () => void;
  api.post.mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve({ data: { ok: true } }); }));
  await show();
  click("同步账户");
  expect(button("同步账户")).toBeDisabled();
  click("紧急停单");
  await confirm();
  expect(api.post).toHaveBeenLastCalledWith(path + "halt", { current_password: code }, expect.anything());
  finish();
  await waitFor(() => expect(button("同步账户")).toBeEnabled());
});

it("keeps the historical manual risk block visible after the fresh account state loads", async () => {
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409, data: { error: {
    code: "venue_risk", message: "raw upstream detail", fields: [{ field: "risk", code: "recovery" }],
  } } } });
  await show();
  ticket();
  click("核对实盘委托");
  await confirm(request.confirmation);
  await waitFor(() => expect(cache.isFetching()).toBe(0));
  const alert = await screen.findByText(/组合风控未通过.*还原核验未完成/);
  expect(alert).toHaveTextContent(api.post.mock.calls[0][1].request_id);
  expect(alert).not.toHaveTextContent("raw upstream detail");
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("pins the selected instrument and discards the ticket on an account rebind", async () => {
  await show("/venues?account=primary&tab=orders&instrument=swap-BTCUSDT-isolated&quantity=42");
  expect(screen.getByDisplayValue(/BTCUSDT · .*2×/)).toBeInTheDocument();
  type("限价 (USDT)", "50000");
  account.review_id = "c".repeat(64);
  await cache.invalidateQueries({ queryKey: ["exchange", "portfolio", "venues"] });
  await waitFor(() => expect(screen.getByLabelText("限价 (USDT)")).toHaveValue(""));
  expect(api.post).not.toHaveBeenCalled();
});

it("refuses to fall back when the linked instrument is no longer available", async () => {
  await show("/venues?account=primary&tab=orders&instrument=swap-ETHUSDT-isolated");
  expect(screen.queryByLabelText("限价 (USDT)")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("enforces price ticks, size steps, mark bands, account limits and user confirmation for live spot", async () => {
  await show();
  ticket();
  for (const price of ["49999.99", "1e2", "52500.1"]) {
    type("限价 (USDT)", price);
    expect(button("核对实盘委托")).toBeDisabled();
  }
  type("限价 (USDT)", "50000");
  for (const quantity of ["0.0001", "0.003", "0.0011"]) {
    type("数量 (BTC)", quantity);
    expect(button("核对实盘委托")).toBeDisabled();
  }
  type("数量 (BTC)", "0.002");
  click("核对实盘委托");
  expect(api.post).not.toHaveBeenCalled();
  expect(within(screen.getByRole("dialog")).getByText("100 USDT")).toBeVisible();
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "orders", {
    ...request, symbol: "BTCUSDT", product: "spot", quantity: "0.002", price: "50000", side: "BUY",
    leverage: "1", position_mode: "net", margin_mode: "cash", reduce_only: false, request_id: expect.any(String),
  }, expect.anything());
  expect(JSON.stringify(cache.getQueryCache().getAll().map(q => q.state))).not.toContain(code);
});

it("only reduces opposite net positions when stale and never offers hedge instruments", async () => {
  account.writable = false;
  account.instruments.push({ ...account.instruments[1], position_mode: "hedge", margin_mode: "cross" });
  await show();
  click("实盘委托");
  expect(screen.getByLabelText("合约或现货").children).toHaveLength(2);
  type("合约或现货", "swap-BTCUSDT-isolated");
  type("限价 (USDT)", "50000");
  type("数量 (张)", "2");
  expect(screen.getByRole("checkbox")).toBeChecked();
  expect(screen.getByRole("checkbox")).toBeDisabled();
  expect(button("核对实盘委托")).toBeDisabled();
  type("方向", "SELL");
  click("核对实盘委托");
  expect(within(screen.getByRole("dialog")).getByText("100 USDT")).toBeVisible();
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "orders", expect.objectContaining({
    ...request, side: "SELL", reduce_only: true, product: "swap", margin_mode: "isolated", leverage: "2",
  }), expect.anything());
});

it.each([true, false])("keeps a forced reduction through risk recovery (initially restricted: %s)", async initially => {
  account.writable = !initially;
  const refresh = (writable: boolean, quantity: string) => cache.setQueryData(
    ["exchange", "portfolio", "venues", wallet.user.id], { ...state,
      accounts: [{ ...account, writable, positions: [{ ...account.positions[0], quantity }] }],
      risk: { ...tripped(), circuit: null, reasons: writable ? [] : ["stale"], manual_room: writable ? "250" : "0" },
    });
  await show("/venues?tab=orders");
  type("合约或现货", "swap-BTCUSDT-isolated");
  type("限价 (USDT)", "50000");
  type("数量 (张)", "2");
  type("方向", "SELL");
  if (!initially) {
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    refresh(false, "2");
  }
  await waitFor(() => expect(screen.getByRole("checkbox")).toBeDisabled());
  expect(screen.getByRole("checkbox")).toBeChecked();
  refresh(true, "1");
  await waitFor(() => expect(screen.getByRole("checkbox")).toBeEnabled());
  expect(screen.getByRole("checkbox")).toBeChecked();
  expect(button("核对实盘委托")).toBeDisabled();
  if (initially) {
    fireEvent.click(screen.getByRole("checkbox", { name: "只减仓" }));
    expect(button("核对实盘委托")).toBeEnabled();
    fireEvent.click(screen.getByRole("checkbox", { name: "只减仓" }));
    expect(button("核对实盘委托")).toBeDisabled();
  }
  type("数量 (张)", "1");
  click("核对实盘委托");
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "orders", expect.objectContaining({
    ...request, side: "SELL", reduce_only: true, product: "swap", quantity: "1",
  }), expect.anything());
});

it("withdraws a reduction confirmation when the position changes within the same sync second", async () => {
  await show("/venues?tab=orders");
  type("合约或现货", "swap-BTCUSDT-isolated");
  type("限价 (USDT)", "50000");
  type("数量 (张)", "2");
  type("方向", "SELL");
  fireEvent.click(screen.getByRole("checkbox", { name: "只减仓" }));
  click("核对实盘委托");
  type("当前密码", code);
  type(/手动输入/, request.confirmation);
  expect(button("核对后确认 · 提交真实委托")).toBeEnabled();
  cache.setQueryData(["exchange", "portfolio", "venues", wallet.user.id], {
    ...state, accounts: [{ ...account, positions: [{ ...account.positions[0], quantity: "1" }] }],
  });
  const dialog = screen.getByRole("dialog");
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("账户状态已变化");
  expect(button("核对后确认 · 提交真实委托")).toBeDisabled();
  fireEvent.submit(dialog.querySelector("form")!);
  expect(api.post).not.toHaveBeenCalled();
});

it("discards confirmation when the linked instrument changes on the same account", async () => {
  await show();
  ticket();
  click("核对实盘委托");
  type(/手动输入/, request.confirmation);
  fireEvent.click(screen.getByText("Swap ticket"));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("invalidates a pending order confirmation if the account changes", async () => {
  await show();
  ticket();
  click("核对实盘委托");
  type(/手动输入/, request.confirmation);
  cache.setQueryData(["exchange", "portfolio", "venues", wallet.user.id], {
    ...state, accounts: [{ ...account, armed: false }],
  });
  expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("账户状态已变化");
  expect(button("核对后确认 · 提交真实委托")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("leaves a request ID for uncertain replies and never sends a second order automatically", async () => {
  api.post.mockRejectedValueOnce(new Error("private failure"));
  await show();
  ticket();
  click("核对实盘委托");
  await confirm(request.confirmation);
  const warning = await screen.findByRole("alert");
  expect(warning).toHaveTextContent(api.post.mock.calls[0][1].request_id);
  expect(warning).not.toHaveTextContent("private failure");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(button("核对实盘委托")).toBeDisabled();
});

it("authorizes an independent budget and lets a paused source exit without submitting a new live order", async () => {
  await show();
  click("自动交易授权");
  type("信号来源", source.id);
  type("独立预算 (USDT)", plan.budget);
  click("授权实盘计划");
  expect(screen.getByRole("dialog")).toHaveTextContent("待授权的策略版本 · v2");
  account.plans = [{ ...plan, status: "paused" }];
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "plans", {
    ...request, source_id: source.id, source_release: source.source_release, budget: plan.budget, request_id: expect.any(String),
  }, expect.anything());
  fireEvent.click(await screen.findByRole("button", { name: "退出计划" }));
  await confirm();
  expect(api.post).toHaveBeenLastCalledWith(path + "plans/plan-1/exit", { current_password: code }, expect.anything());
});


it("disables unsupported native types and never converts the choice to a plain limit", async () => {
  await show();
  ticket();
  for (const label of ["止盈限价", "止损限价", "条件限价", "OCO 止盈止损"])
    expect(screen.getByRole("option", { name: label })).toBeDisabled();
  expect(screen.getByText(/未提供该原生指令/)).toBeVisible();
  type("委托类型", "trigger");
  type("触发价 (USDT)", "51000");
  expect(button("核对实盘委托")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("checks both OCO limits and signs only after an exact typed confirmation", async () => {
  account.instruments[0].native = ["oco"];
  await show();
  ticket();
  type("委托类型", "oco");
  type("止盈触发价 (USDT)", "49000");
  type("止盈限价 (USDT)", "49050");
  type("止损触发价 (USDT)", "51000");
  type("止损限价 (USDT)", "51050.01");
  expect(button("核对实盘委托")).toBeDisabled();
  type("止损限价 (USDT)", "51050");
  type("数量 (BTC)", "0.002");
  expect(button("核对实盘委托")).toBeDisabled();
  type("数量 (BTC)", "0.001");
  click("核对实盘委托");
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent("51050");
  expect(dialog).toHaveTextContent("49050");
  expect(dialog).toHaveTextContent("51.05 USDT");
  expect(api.post).not.toHaveBeenCalled();
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "orders", expect.objectContaining({
    ...request, price: "49050", quantity: "0.001",
    native: { kind: "oco", trigger: "49000", stop_trigger: "51000", stop_price: "51050" },
  }), expect.anything());
});

it("reviews a partial order as total quantity and pins the amendment to the order revision", async () => {
  account.instruments[0].native = ["amend_quantity"];
  account.orders = [{ request_id: "order-1", client_id: "client", product: "spot", symbol: "BTCUSDT",
    side: "SELL", status: "partial", venue_order_id: "72", revision: 8, price: "50000", quantity: "0.002",
    filled: "0.0008", created_at: 1800000000, leverage: "1", margin_mode: "cash", position_mode: "net",
    reduce_only: false, plan_id: null }];
  await show("/venues?account=primary&tab=orders");
  click("改单");
  expect(screen.getByLabelText("新限价 (USDT)")).toBeDisabled();
  type("新委托总量", "0.0008");
  expect(button("修改实盘委托")).toBeDisabled();
  type("新委托总量", "0.001");
  click("修改实盘委托");
  expect(screen.getByRole("dialog")).toHaveTextContent("0.002 → 0.001");
  expect(api.post).not.toHaveBeenCalled();
  await confirm(request.confirmation);
  expect(api.post).toHaveBeenCalledWith(path + "orders/order-1/amend", {
    ...request, request_id: expect.any(String), quantity: "0.001", price: "50000", revision: 8,
  }, expect.anything());
  expect(api.post).toHaveBeenCalledTimes(1);
});


it("uses the original reservation after an earlier size reduction without allowing a size increase", async () => {
  account.instruments[0].native = ["amend_quantity", "amend_price"];
  account.orders = [{ request_id: "order-2", client_id: "client", product: "spot", symbol: "BTCUSDT",
    side: "BUY", status: "open", venue_order_id: "75", revision: 4, price: "50000", quantity: "0.001",
    filled: "0", created_at: 1800000000, leverage: "1", margin_mode: "cash", position_mode: "net",
    amended: true, reserved_notional: "51.00000000", reduce_only: false, plan_id: null }];
  await show("/venues?account=primary&tab=orders");
  click("改单");
  expect(screen.getByText(/原预留金额/)).toHaveTextContent("51 USDT");
  type("新限价 (USDT)", "51000.1");
  expect(button("修改实盘委托")).toBeDisabled();
  type("新限价 (USDT)", "51000");
  expect(button("修改实盘委托")).toBeEnabled();
  type("新委托总量", "0.002");
  expect(button("修改实盘委托")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});
