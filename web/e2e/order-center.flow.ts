import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import type { CenterOrder, Detail, Page } from "../src/exchange/orderCenterModel";

test.use({ serviceWorkers: "block" });

test("local wizard, real paper lifecycle and isolated original-order verification", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", e => errors.push(e));
  const calls: string[] = [];
  const width = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);
  // Only the local application receives requests. Never load a real vault or
  // send a command to a configured exchange during this flow.
  const responses = await registerForExchange(page, "/connections", crypto.randomUUID());
  const wizard = page.locator(".keyring");
  await wizard.getByText("连接向导").click();
  await expect(wizard).toContainText("vault_cli --mode practice --owner");
  await expect(wizard).toContainText("-UseExchangeVault");
  await expect(wizard.locator("input")).toHaveCount(0);
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("wizard.png"), fullPage: true });
  await page.goto("/trade/BTCUSDT");
  const ticket = page.locator("#order");
  await ticket.getByRole("combobox", { name: "执行方式" }).selectOption("FOK");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.0001");
  await ticket.getByRole("button", { name: "练习买入 BTC" }).click();
  await expect(page.locator(".activity tbody")).toContainText("0.0001");
  await page.getByRole("button", { name: "当前委托 (0)" }).click();
  await expect(page.getByText("没有未成交委托")).toBeVisible();
  const fills = page.getByRole("link", { name: "查看最近成交" });
  await expect(fills).toHaveAttribute("href", "/orders?symbol=BTCUSDT");
  await fills.click();
  if (info.project.use.isMobile) {
    const filter = page.getByRole("button", { name: /筛选条件.*BTCUSDT/ });
    await expect(filter).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByRole("combobox", { name: "交易对筛选" })).toHaveCount(0);
    await filter.click();
  }
  await expect(page.getByRole("combobox", { name: "交易对筛选" })).toHaveValue("BTCUSDT");
  await page.goto("/orders");
  await page.locator(".trade-report").getByRole("link", { name: "统一订单" }).click();
  const base = "/api/v1/exchange/order-center";
  const center = page.locator(".order-center"), detail = center.locator(".oc-detail");
  await expect(center.locator(".oc-row")).toHaveCount(1);
  if (info.project.use.isMobile) {
    const toggle = center.getByRole("button", { name: "筛选条件" });
    await toggle.click();
    await center.getByLabel("交易对代码").fill("btcusdt");
    await center.getByRole("button", { name: "筛选订单" }).click();
    await expect(center.getByRole("button", { name: /筛选条件.*BTCUSDT/ })).toHaveAttribute("aria-expanded", "false");
  }
  const report = center.getByRole("region", { name: "执行质量分析" });
  await report.getByRole("button", { name: /执行质量分析/ }).click();
  const stats = report.getByRole("article", { name: "本机练习" });
  await expect(stats).toContainText("订单数 1");
  await expect(stats).toContainText("100%");
  await expect(stats).toContainText("成交滑点 · 下单时对手价");
  const recent = page.waitForResponse(r => new URL(r.url()).pathname === base + "/quality" &&
    new URL(r.url()).searchParams.get("window_days") === "7");
  await report.getByLabel("订单更新时间").selectOption("7");
  expect((await recent).ok()).toBe(true);
  await expect(stats).toContainText("首笔成交用时");
  await width();
  await report.getByRole("button", { name: /执行质量分析/ }).click();
  const local = center.getByRole("button", { name: /查看该订单详情.*BTCUSDT/ });
  if (info.project.use.isMobile) {
    await expect(local).toHaveAttribute("aria-expanded", "false");
    await expect(local).not.toHaveAttribute("aria-pressed");
    await expect(local.locator(":scope > svg")).toBeVisible();
    await local.press("Enter");
    const back = detail.getByRole("button", { name: "返回订单列表" });
    await expect(back).toBeFocused();
    await back.press("Enter");
    await expect(local).toBeFocused();
  }
  await local.click();
  await expect(detail).toContainText("0.0001");
  await expect(detail).toContainText("手续费变动");
  await expect(detail.getByRole("button", { name: "核验原单" })).toHaveCount(0);
  await detail.getByText("单笔执行质量").click();
  await expect(detail.locator(".oq-order")).toContainText("成交比例 100%");
  await expect(detail.locator(".oq-order")).toContainText("下单时对手价");
  await detail.getByText("执行诊断").click();
  const steps = detail.locator(".execution-evidence li");
  await expect(steps.filter({ hasText: "成交明细" })).toContainText("有记录");
  await expect(steps.filter({ hasText: "账务记录" })).toContainText("有记录");
  await expect(steps.filter({ hasText: "账单核对" })).toHaveCount(0);
  await width();
  const data: Page = await responses.get(base)!.json();
  const paper = data.items[0];
  expect(paper.environment).toBe("paper");
  expect(paper.quote).toBe("USDT");
  const localLink = detail.getByRole("link", { name: "前往原订单页" });
  await expect(localLink).toHaveAttribute("href", "/orders?symbol=BTCUSDT&order_id=" + paper.reference);
  await localLink.click();
  await expect(page.getByRole("dialog", { name: "订单详情" })).toContainText(paper.reference);
  await page.reload();
  await expect(page.getByRole("dialog", { name: "订单详情" })).toContainText(paper.reference);
  const rid = crypto.randomUUID();
  const original = "/api/v1/exchange/venues/qa-only/orders/" + rid + "/refresh";
  const row: CenterOrder = { ...paper, reference: rid, source: "plan", origin: "live", environment: "live",
    venue: "okx", site: "global", account: "qa-only", current_account: "qa-only",
    active: true, recoverable: true, status: "cancel_pending", attention: "cancel_pending",
    client_id: "c".repeat(32), venue_order_id: "87", quantity: "0.01", price: "50200", filled: "0.005" };
  const demo: CenterOrder = { ...paper, reference: rid, origin: "demo", environment: "demo", source: "rehearsal",
    venue: "okx", site: "us", status: "canceled", venue_order_id: "87", filled: "0" };
  const fixture: Detail = { owner_id: data.owner_id, order: row, attributed: "0.005",
    diagnostics: { reason: "cancel_pending", next: "verify_order", source_order: "copy-35", plan_id: crypto.randomUUID(),
      steps: [
        { stage: "signal", state: "recorded", at: row.updated_at - 61, reference: "35" },
        { stage: "risk", state: "recorded", at: row.updated_at - 60, reference: null },
        { stage: "submission", state: "recorded", at: row.updated_at - 60, reference: rid },
        { stage: "receipt", state: "waiting", at: row.updated_at - 58, reference: "87" },
        { stage: "fills", state: "recorded", at: row.updated_at - 40, reference: "3456" },
        { stage: "ledger", state: "missing", at: null, reference: null },
        { stage: "reconciliation", state: "missing", at: null, reference: null },
      ] },
    fees: [{ amount: "-0.1255", asset: "USDT" }], events: [
      { operation: "place_intent", at: row.updated_at - 60, status: "submitting" },
      { operation: "place", at: row.updated_at - 58, status: "open", filled: "0" },
      { operation: "fill", at: row.updated_at - 40, quantity: "0.005", price: "50200", fee: "-0.1255", fee_asset: "USDT", event_id: "3456" },
      { operation: "cancel_intent", at: row.updated_at, status: "cancel_pending", filled: "0.005" },
    ] };
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const url = new URL(route.request().url());
    if (url.pathname === base) {
      const items = [row, demo, paper].filter(r => url.searchParams.get("view") !== "attention" || r.attention);
      return route.fulfill({ json: { ...data, accounts: ["qa-only"], items } });
    }
    if (url.pathname === base + "/live/" + rid) return route.fulfill({ json: fixture });
    return route.continue();
  });
  await page.context().route(url => /^\/api\/v1\/exchange\/(venues|connections)\//.test(url.pathname), route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    calls.push(path);
    if (path !== original || req.method() !== "POST" || req.postData() !== "{}") return route.abort();
    Object.assign(row, { status: "canceled", active: false, attention: null, recoverable: false });
    Object.assign(fixture.diagnostics!, { next: "reconcile", reason: "no_evidence" });
    Object.assign(fixture.diagnostics!.steps[3], { state: "recorded", at: row.updated_at + 3 });
    fixture.events.push({ operation: "fetch", at: row.updated_at + 3, status: "canceled", filled: "0.005" });
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto("/order-center");
  await expect(center.locator(".oc-row")).toHaveCount(3);
  await expect(detail).toContainText("撤单期间仍可能成交");
  await expect(page.locator(".source-banner")).toHaveCount(0);
  await expect(detail.locator(".place")).toHaveCount(0);
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("center.png"), fullPage: true });
  await center.getByRole("button", { name: "需要核对", exact: true }).click();
  const active = center.locator(".oc-row");
  await expect(active).toHaveCount(1);
  await active.click();
  await expect(detail).toBeVisible();
  await expect(detail).toContainText("qa-only");
  await expect(detail).toContainText("0.005 / 0.01");
  await expect(detail).toContainText("3456");
  await detail.getByText("执行诊断").click();
  await expect(steps.filter({ hasText: "订单回报" })).toContainText("等待中");
  await expect(steps.filter({ hasText: "账务记录" })).toContainText("无记录");
  await expect(detail.getByRole("link", { name: /查看来源练习单/ })).toHaveAttribute("href", "/order-center?environment=paper&q=copy-35");
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("timeline.png"), fullPage: true });
  expect(calls).toEqual([]);
  await detail.getByRole("button", { name: "核验原单" }).click();
  await expect(detail.locator(".oc-header")).toContainText("已撤销");
  await expect(steps.filter({ hasText: "订单回报" })).toContainText("有记录");
  await expect(detail.locator(".execution-diagnostics summary")).toContainText("缺少核验依据");
  await expect(steps.filter({ hasText: "账务记录" })).toContainText("无记录");
  await expect(detail.getByRole("button", { name: "核验原单" })).toHaveCount(0);
  if (info.project.use.isMobile) await detail.getByRole("button", { name: "返回订单列表" }).click();
  await expect(center.getByText("没有符合条件的订单")).toBeVisible();
  expect(calls).toEqual([original]);
  expect(errors).toEqual([]);
});
