import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { quotes, wallet } from "./fixtures.testdata";
import Assistant from "./Assistant";
import type { Answer } from "./assistantEvidence";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
let owner = wallet.user.id;
let round = 0;
let plans: object[] = [];
const originalDialog = HTMLDialogElement.prototype.showModal;
vi.mock("./data", () => ({
  useExchange: () => ({ signedIn: true, snapshot: quotes, portfolio: { ...wallet, copies: plans, reset_at: round, user: { ...wallet.user, id: owner } } }),
}));
let cache: QueryClient;
const answer: Answer = {
  owner_id: owner,
  at: quotes.time, intent: "market", engine: "local", source: "local_synthetic", symbol: "BTCUSDT",
  findings: ["down"], facts: [{ key: "change_pct", value: "-2.5", unit: "%" }], draft: null,
  citations: [{ source: "market", at: quotes.time, start: null, provider: "local_synthetic" }],
};

function Page({ state }: { state?: unknown }) {
  return <QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={[{ pathname: "/assistant", state }]}><Assistant /></MemoryRouter>
  </QueryClientProvider>;
}
function ask(text: string) {
  fireEvent.change(screen.getByLabelText("你的问题"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "提问" }));
}

beforeEach(() => {
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  owner = wallet.user.id;
  round = 0;
  plans = [];
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  api.get.mockImplementation(async (url: string) => ({ data: url.endsWith("/strategies")
    ? { templates: [{ id: "dca" }] } : { model_available: true } }));
  api.post.mockResolvedValue({ data: answer });
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(() => 1);
});
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = originalDialog;
  cache.clear();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

it("uses offline classification by default, formats signed data once and explains fallback", async () => {
  render(<Page />);
  const toggle = await screen.findByRole("checkbox");
  expect(toggle).not.toBeChecked();
  ask("比特币行情");
  await screen.findByText("价格下跌 2.5%。");
  expect(screen.getByText("-2.5%")).toBeVisible();
  expect(api.post.mock.calls[0][1]).toEqual({ symbol: "BTCUSDT", question: "比特币行情", use_model: false });
  expect(screen.getByRole("link", { name: /本机合成/ })).toHaveAttribute("href", "/trade/BTCUSDT");
  fireEvent.click(toggle);
  api.post.mockResolvedValueOnce({ data: { ...answer, engine: "fallback" } });
  fireEvent.click(screen.getByRole("button", { name: "重新分析" }));
  await screen.findByText(/已改用离线分析/);
  expect(api.post.mock.calls[1][1].use_model).toBe(true);
});

it("clears private questions and aborts the previous owner's request on account change", async () => {
  const screenView = render(<Page />);
  ask("个人记录");
  await screen.findByRole("article");
  api.post.mockReturnValueOnce(new Promise(() => {}));
  ask("仅自己可见");
  const signal = api.post.mock.calls[1][2].signal;
  owner = "other";
  screenView.rerender(<Page />);
  expect(signal.aborted).toBe(true);
  expect(screen.queryByText(/个人记录/)).toBeNull();
  expect(screen.getByLabelText("你的问题")).toHaveValue("");
  expect(JSON.stringify(cache.getQueryCache().getAll().map(q => q.queryKey))).not.toContain("个人记录");
});

it("only fills a template example and preserves the question for a manual retry", async () => {
  render(<Page />);
  fireEvent.click(await screen.findByRole("button", { name: "定期买入" }));
  expect(api.post).not.toHaveBeenCalled();
  const text = "生成 DCA 6 策略，预算 1000 USDT";
  expect(screen.getByLabelText("你的问题")).toHaveValue(text);
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "rate_limited" } } } });
  fireEvent.click(screen.getByRole("button", { name: "提问" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("请求过于频繁");
  expect(screen.getByLabelText("你的问题")).toHaveValue(text);
  expect(api.post).toHaveBeenCalledTimes(1);
});

const id = "7f6b20af-caf2-4b5c-8f12-4e40520dd13c";
const paperOrder: Answer = {
  ...answer, intent: "anomalies", findings: ["flagged", "truncated"],
  citations: [{ source: "orders", at: quotes.time, start: null, provider: null }],
  facts: [{ key: "sampled", value: "8", unit: "" }, { key: "flagged", value: "1", unit: "" }],
  records: [{ kind: "order", reference: "copy-37", at: quotes.time, symbol: "ETHUSDT", reason: "adverse",
    status: "FILLED", product: "spot", side: "BUY", benchmark: "signal_close",
    facts: [{ key: "price", value: "4210", unit: "USDT" }, { key: "slippage_bps", value: "10.5", unit: "bp" }] }],
};

it("links both the citation and evidence to the returned parent when a fill was selected", async () => {
  render(<Page state={{ analysis: { owner, kind: "order", reference: id } }} />);
  api.post.mockResolvedValueOnce({ data: paperOrder });
  ask("分析订单异常");
  await screen.findByText("10.5 bp");
  expect(screen.getAllByRole("link").map(link => link.getAttribute("href"))
    .filter(href => href?.startsWith("/order-center"))).toEqual(Array(2).fill("/order-center?environment=paper&q=copy-37"));
});

it("keeps the selected paper order on retry without sending a question on navigation", async () => {
  render(<Page state={{ analysis: { owner, kind: "order", reference: "copy-37" } }} />);
  expect(screen.getByLabelText("你的问题")).toHaveValue("查询订单");
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValue({ data: paperOrder });
  ask("分析订单异常");
  await screen.findByText("10.5 bp");
  expect(screen.getByText("成交均价")).toBeVisible();
  expect(screen.getByText(/不利滑点达到 10 基点/)).toBeVisible();
  expect(screen.getByRole("link", { name: "查看订单" })).toHaveAttribute("href", "/order-center?environment=paper&q=copy-37");
  fireEvent.click(screen.getByRole("button", { name: "重新分析" }));
  await screen.findByText("10.5 bp");
  expect(api.post.mock.calls.map(([url, payload]) => [url, payload.order_id]))
    .toEqual([["/exchange/assistant", "copy-37"], ["/exchange/assistant", "copy-37"]]);
  fireEvent.click(screen.getByRole("button", { name: "修改问题" }));
  fireEvent.click(screen.getByRole("button", { name: "取消指定记录" }));
  expect(screen.getByLabelText("你的问题")).toHaveValue("");
  ask("分析持仓");
  expect(api.post.mock.calls[2][1]).not.toHaveProperty("order_id");
  await screen.findByRole("article");
});

it("only explains recorded strategy decisions and links back to the exact version history", async () => {
  render(<Page state={{ analysis: { owner, kind: "strategy", reference: id } }} />);
  api.post.mockResolvedValueOnce({ data: {
    ...answer, intent: "explain", findings: ["no_evidence"], facts: [],
    records: [{ kind: "strategy", symbol: "BTCUSDT", template: "sma_cross", params: { fast: 5, slow: 30 },
      status: "RUNNING", version: 4, reason: "no_evidence", at: quotes.time, reference: id, facts: [] }],
  } });
  fireEvent.click(screen.getByRole("button", { name: "提问" }));
  await screen.findByText(/快线上穿慢线/);
  expect(screen.getByText(/均线交叉 · 5\/30 · v4/)).toBeVisible();
  expect(screen.getByText(/当前版本没有可核对/)).toBeVisible();
  expect(screen.getByRole("link", { name: "查看策略版本" })).toHaveAttribute("href", "/strategies?tab=versions&plan=" + id);
  expect(api.post.mock.calls[0][1]).toMatchObject({ plan_id: id, question: "解释我的策略" });
  expect(screen.queryByText("带入策略中心回测")).toBeNull();
});

it("ignores a foreign selector and discards a mismatched owner's late private response", async () => {
  render(<Page state={{ analysis: { owner: "other", kind: "order", reference: id } }} />);
  expect(screen.getByLabelText("你的问题")).toHaveValue("");
  api.post.mockResolvedValueOnce({ data: { ...paperOrder, owner_id: "other" } });
  ask("查询订单");
  expect(await screen.findByRole("alert")).toHaveTextContent("无法核对当前账户");
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("order_id");
  expect(screen.queryByRole("article")).toBeNull();
  expect(screen.queryByText("本次提问")).toBeNull();
});

it("links an individual day and both comparison periods with the same symbol", async () => {
  const at = Date.UTC(2026, 1, 1, 4) / 1000;
  render(<Page />);
  api.post.mockResolvedValueOnce({ data: { ...answer, at, intent: "report", findings: ["truncated"],
    facts: [{ key: "prior_pnl", value: "-1", unit: "USDT" }, { key: "pnl_change", value: "3", unit: "USDT" }],
    records: [{ kind: "day", symbol: "BTCUSDT", reference: "2026-02-01", at, reason: "gain", facts: [] }],
    citations: [0, 7].map(days => ({ source: "review", start: at - (days + 6) * 86400, at: at - days * 86400 })),
  } });
  ask("生成最近 7 天复盘报告");
  await screen.findByText("净损益变化");
  expect(screen.getByRole("link", { name: "查看当日复盘" })).toHaveAttribute("href",
    "/review?start=2026-02-01&end=2026-02-01&symbol=BTCUSDT");
  expect(screen.getByRole("link", { name: /上期同期/ })).toHaveAttribute("href",
    "/review?start=2026-01-19&end=2026-01-25&symbol=BTCUSDT");
});

it("compares only explicitly chosen personal releases, preserves the pair on retry and clears it on reset", async () => {
  const next = "e78f54a6-d29e-4984-9b45-2aca2691c70f";
  const one = { id, origin: "strategy", status: "RUNNING", symbol: "BTCUSDT", template: "dca", version: 1, budget: "80" };
  plans = [one, { ...one, id: next, status: "PAUSED", symbol: "ETHUSDT" }, { ...one, origin: "trader", id: "foreign" }];
  api.post.mockResolvedValue({ data: {
    ...answer, intent: "compare", symbol: null, facts: [], citations: [],
    findings: ["incomplete_release", "small_sample", "mixed_symbols"],
    records: [next, id].map((reference, i) => ({
      kind: "strategy", reference, reason: "no_evidence", status: "RUNNING", template: "dca",
      version: 1, symbol: i ? "BTCUSDT" : "ETHUSDT", params: { interval_bars: 6 }, at: quotes.time,
      release: i ? reference : undefined, fill_order: i ? "copy-31" : null,
      facts: i ? [{ key: "realized_pnl", value: "-1.2", unit: "USDT" }] : [],
    })),
  } });
  const view = render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "指定两条策略" }));
  expect(screen.getAllByRole("checkbox", { name: /USDT/ })).toHaveLength(2);
  fireEvent.click(screen.getByRole("checkbox", { name: /ETHUSDT/ }));
  const compare = screen.getByRole("button", { name: /对比选中策略/ });
  expect(compare).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: /BTCUSDT/ }));
  fireEvent.click(compare);
  expect(await screen.findByRole("table")).toHaveTextContent("—-1.2 USDT");
  expect(screen.getByRole("link", { name: "回查模拟成交" })).toHaveAttribute("href", "/orders?order_id=copy-31");
  expect(screen.getByText(/样本不足以排名/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "重新分析" }));
  await screen.findByRole("table");
  expect(api.post.mock.calls).toHaveLength(2);
  for (const [url, payload] of api.post.mock.calls) {
    expect(url).toBe("/exchange/assistant");
    expect(payload).toMatchObject({ compare_ids: [next, id], use_model: false });
  }
  round++;
  view.rerender(<Page />);
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("本次提问")).toBeNull();
});

it("labels the loss streak period separately from the full behavior window and links missing evidence", async () => {
  const at = Date.UTC(2026, 3, 20, 8) / 1000;
  api.post.mockResolvedValueOnce({ data: { ...answer, intent: "behavior", facts: [
    { key: "loss_streak", value: "2", unit: "" }], findings: ["truncated"],
    citations: [{ source: "review", at, start: at - 6 * 86400 },
      { source: "review", at: at - 86400, start: at - 3 * 86400 }] } });
  render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "交易行为" }));
  expect(await screen.findByRole("link", { name: /最长连续亏损区间/ })).toHaveAttribute("href",
    "/review?start=2026-04-17&end=2026-04-19&symbol=BTCUSDT");
  expect(screen.queryByText(/上期同期/)).toBeNull();
  api.post.mockResolvedValueOnce({ data: { ...answer, intent: "diagnosis", findings: ["evidence_gap"],
    facts: [{ key: "up_shock", value: "-9", unit: "USDT" }],
    citations: [{ source: "orders", at, reference: "copy-81", sequence: 81 }] } });
  fireEvent.click(screen.getByRole("button", { name: "账户诊断" }));
  await screen.findByText(/部分平仓缺少可靠/);
  expect(screen.getByRole("link", { name: /#81/ })).toHaveAttribute("href", "/order-center?environment=paper&q=copy-81");
  expect(screen.getByText("价格上涨 5% 时权益变动")).toBeVisible();
  expect(screen.queryByText("胜率")).toBeNull();
});

it("does not present a different pair from the same owner's previous comparison", async () => {
  const base = { origin: "strategy", status: "RUNNING", symbol: "BTCUSDT", template: "dca", budget: "80" };
  plans = [{ ...base, id }, { ...base, id: "a6cf096e-bd4f-4464-ad76-e4b6a5958076", symbol: "ETHUSDT" }];
  api.post.mockResolvedValueOnce({ data: { ...answer, intent: "compare", records: [
    { kind: "strategy", reference: id }, { kind: "strategy", reference: "not-selected" },
  ] } });
  render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "指定两条策略" }));
  for (const check of screen.getAllByRole("checkbox", { name: /USDT/ })) fireEvent.click(check);
  fireEvent.click(screen.getByRole("button", { name: /对比选中策略/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("无法核对");
  expect(screen.queryByRole("table")).toBeNull();
});

it("shows the exact completed closes, separates missing data from flat prices and clears research on reset", async () => {
  const view = render(<Page />);
  const end = Date.UTC(2026, 1, 1, 0, 10) / 1000;
  const trend = { start: end - 1200, end, unit: "USDT", closes: Array(21).fill("42"),
    direction: "flat", change_pct: "0", sma5: 42, sma20: 42, rsi14: null };
  api.post.mockResolvedValueOnce({ data: { ...answer, at: end, findings: [], facts: [], research: { trend } } });
  ask("BTC 短线趋势");
  await screen.findByText("收盘价没有变化，无法判断动量。");
  fireEvent.click(screen.getByText(/核对 21 个一分钟收盘价/));
  expect(view.container.querySelectorAll(".ai-research time")).toHaveLength(21);
  expect(screen.getByText("23:50:00")).toBeVisible();
  expect(screen.getByText("00:10:00")).toBeVisible();
  expect(screen.getByText("RSI 14").nextElementSibling).toHaveTextContent("—");
  api.post.mockResolvedValueOnce({ data: { ...answer, research: { trend: null } } });
  fireEvent.click(screen.getByRole("button", { name: "重新分析" }));
  expect(await screen.findByText(/缺少最近连续 21 根/)).toBeVisible();
  expect(screen.queryByText("SMA 5")).toBeNull();
  round++;
  view.rerender(<Page />);
  expect(screen.queryByRole("article")).toBeNull();
});

it("keeps exposure shocks and per-symbol review links scoped to their evidence", async () => {
  const at = Date.UTC(2026, 1, 8, 8) / 1000;
  const exposure = { at, gross: "12", sequence: 82,
    rows: [{ symbol: "BTCUSDT", gross: "12", mark: "43000", unit: "USDT", share: "100", down: "-0.6", up: "0.6" }] };
  const attribution = { start: at - 6 * 86400, at, rows: [
    { symbol: "ETHUSDT", fills: 2, closed: 1, realized_pnl: "-2.1", fees: null },
    { symbol: "BTCUSDT", fills: 1, closed: 0, realized_pnl: null, fees: "0.10" },
  ] };
  api.post.mockResolvedValueOnce({ data: { ...answer, intent: "diagnosis", symbol: null, facts: [], findings: [],
    research: { exposure, attribution }, citations: [] } });
  render(<Page />);
  ask("账户诊断");
  await screen.findByText("持仓集中度");
  expect(screen.getByRole("meter", { name: "BTCUSDT" })).toHaveAttribute("value", "100");
  expect(screen.getByText("-0.6 USDT")).toBeVisible();
  expect(screen.getByText("0.6 USDT")).toBeVisible();
  expect(screen.getByText("-2.1")).toBeVisible();
  expect(screen.getAllByText("—")).toHaveLength(2);
  expect(screen.getByRole("link", { name: "核对组合压力测试" })).toHaveAttribute("href", "/stress");
  expect(screen.getByRole("link", { name: "ETHUSDT" })).toHaveAttribute("href",
    "/review?start=2026-02-02&end=2026-02-08&symbol=ETHUSDT");
  expect(screen.getByRole("link", { name: "BTCUSDT" })).toHaveAttribute("href",
    "/review?start=2026-02-02&end=2026-02-08&symbol=BTCUSDT");
  api.post.mockResolvedValueOnce({ data: { ...answer, intent: "diagnosis", research: { exposure: null, attribution: null } } });
  fireEvent.click(screen.getByRole("button", { name: "重新分析" }));
  expect(await screen.findByText(/无法计算集中度/)).toBeVisible();
  expect(screen.getByText(/无法拆解净损益/)).toBeVisible();
  expect(screen.queryByRole("meter")).toBeNull();
});

it("explains the current release with bounded decision history and a direct paper receipt", async () => {
  render(<Page />);
  const record = { kind: "strategy", symbol: "BTCUSDT", template: "dca", params: { interval_bars: 1 },
    status: "RUNNING", version: 1, reason: "SIGNAL", at: quotes.time, reference: id, release: id,
    fill_order: "copy-26", facts: [{ key: "closed", value: "0", unit: "" }, { key: "fills", value: "1", unit: "" },
      { key: "fees", value: "0.03", unit: "USDT" }],
    decisions: [{ at: quotes.time, lane: "paper", status: "filled", reason: "SIGNAL" },
      { at: quotes.time - 60, lane: "paper", status: "started", reason: "ROLLBACK" }] };
  api.post.mockResolvedValueOnce({ data: { ...answer, intent: "explain", findings: [], records: [record] } });
  ask("解释我的策略");
  expect(await screen.findByText(/本批次尚无平仓/)).toBeVisible();
  fireEvent.click(screen.getByText("执行诊断"));
  expect(screen.getByText(/已回退策略版本/)).toBeVisible();
  expect(screen.getByRole("link", { name: "回查模拟成交" })).toHaveAttribute("href", "/orders?order_id=copy-26");
  expect(screen.queryByText("带入策略中心回测")).toBeNull();
});
