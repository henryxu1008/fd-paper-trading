import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import { liveFixture, portfolioFixture } from "./venueFixture";
import type { Overview } from "../src/exchange/venueModel";

test.use({ serviceWorkers: "block" });

test("keep live execution closed by default and review a fixture order in an isolated browser", async ({ page }, info) => {
  const base = "/api/v1/exchange/venues";
  const password = crypto.randomUUID();
  const calls: string[] = [];
  const errors: Error[] = [];
  let fixture: Overview | undefined;
  page.on("pageerror", e => errors.push(e));
  // Only the initial local overview can reach the server. All command
  // requests terminate in the browser with no exchange credentials.
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(base.length);
    if (req.method() === "GET" && !path) return fixture ? route.fulfill({ json: fixture }) : route.continue();
    if (!fixture || req.method() !== "POST") return route.abort();
    const { current_password, confirmation, review_id, ...fields } = req.postDataJSON();
    if (current_password !== password) return route.abort();
    calls.push(path);
    const account = fixture.accounts[0];
    if (path === "/qa-only/orders" && confirmation === "LIVE qa-only" && review_id === account.review_id) {
      account.orders.push({ ...fields, client_id: "fixture", venue_order_id: null, filled: null, plan_id: null,
        status: "unknown", created_at: Math.floor(Date.now() / 1000) });
      account.writable = false;
      fixture.risk = portfolioFixture(account, { reasons: ["uncertain"], manual_room: "0" });
    } else if (path === "/qa-only/recovery" && !confirmation && review_id === account.review_id
        && fields.reviewed === true && fields.recovery_id === account.recovery?.recovery_id && fields.snapshot_revision === 4) {
      delete account.recovery;
    } else if (path === "/qa-only/halt" && !confirmation) {
      account.armed = false;
      account.halted = true;
    } else return route.abort();
    return route.fulfill({ json: { ok: true } });
  });
  const responses = await registerForExchange(page, "/venues", password);
  await expect.poll(() => responses.get(base)?.status()).toBe(200);
  const snapshot: Overview = await responses.get(base)!.json();
  const panel = page.locator(".live-page");
  await expect(panel).toContainText("还没有连接实盘账户");
  await expect(panel).toContainText("真实资金");
  await expect(page.locator(".source-banner")).toHaveCount(0);
  expect(snapshot.accounts).toEqual([]);
  const width = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);
  await width();
  const account = liveFixture();
  fixture = { ...snapshot, accounts: [account], public_quotes: true, total_usdt: account.total_usdt,
    risk: portfolioFixture(account) };
  const button = (name: string) => panel.getByRole("button", { name, exact: true });
  await button("刷新").click();
  await expect(panel).toContainText("实盘已启用");
  await button("实盘委托").click();
  await panel.getByLabel("限价 (USDT)").fill("3100.01");
  await panel.getByLabel("数量 (ETH)").fill("0.01");
  await button("核对实盘委托").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("OKX · qa-only");
  await expect(dialog).toContainText("31.0001 USDT");
  await dialog.getByLabel("当前密码").fill(password);
  const confirm = dialog.getByRole("button", { name: /核对后确认/ });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/手动输入/).fill("LIVE qa-only");
  expect(calls).toHaveLength(0);
  await confirm.click();
  await expect(panel).toContainText("状态待核对");
  await expect(button("核对订单")).toBeEnabled();
  await expect(button("核对实盘委托")).toBeDisabled();
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("venues.png"), fullPage: true });
  await button("紧急停单").click();
  await dialog.getByLabel("当前密码").fill(password);
  await confirm.click();
  await expect(panel).toContainText("已停单");
  expect(calls).toEqual(["/qa-only/orders", "/qa-only/halt"]);
  account.halted = false;
  account.orders = [];
  fixture.risk = portfolioFixture(account, { reasons: ["recovery"], manual_room: "0" });
  account.recovery = { recovery_id: crypto.randomUUID(), started_at: 1800000000, pending: 1, snapshot_revision: 3,
    funds_verified: false, orders_verified: false, can_confirm: false };
  fixture.acceptance = { scope: "matched", complete: false, checks: [
    { id: "restore", status: "failed", disposition: "pending", measured_at: 1800000000,
      measures: { gap_seconds: 20, missing_entries: 2 } },
    { id: "orders", status: "missing" },
  ] };
  await button("刷新").click();
  await expect(button("确认恢复核验")).toBeDisabled();
  await button("发布验收").click();
  await panel.locator(".site-checks summary").click();
  await expect(panel.locator(".site-checks")).toContainText("数据缺口 (s)");
  await width();
  Object.assign(account.recovery, { pending: 0, snapshot_revision: 4, orders_verified: true,
    funds_verified: true, can_confirm: true });
  await button("刷新").click();
  await button("确认恢复核验").click();
  await dialog.getByLabel("当前密码").fill(password);
  await expect(confirm).toBeDisabled();
  await dialog.getByRole("checkbox").check();
  await width();
  await confirm.click();
  await expect(panel.locator(".restore-review")).toHaveCount(0);
  await expect(panel).toContainText("禁止新增委托");
  expect(calls).toEqual(["/qa-only/orders", "/qa-only/halt", "/qa-only/recovery"]);
  expect(errors).toEqual([]);
});
