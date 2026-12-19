import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import type { Account, Overview } from "../src/exchange/venueModel";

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
  const account: Account = {
    id: "qa-only", review_id: "b".repeat(64), venue: "okx", can_write: true, writable: true, armed: true, halted: false, rehearsed: true,
    max_order: "100", max_daily: "200", max_leverage: 2, allow_swap: false, allow_auto: false,
    synced_at: Math.floor(Date.now() / 1000), complete: true, matched: true, total_usdt: "300",
    balances: [{ asset: "USDT", free: "300", locked: "0", total: "300", price: "1" }],
    instruments: [{ product: "spot", symbol: "ETHUSDT", contract_size: "1", leverage: "1", position_mode: "net",
      margin_mode: "cash", mark_price: "3000", tick: "0.01", step: "0.001", minimum: "0.001" }],
    unpriced: [], positions: [], changes: [], orders: [], plans: [], events: [], audit: [],
  };
  fixture = { ...snapshot, accounts: [account], public_quotes: true, total_usdt: account.total_usdt };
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
  expect(errors).toEqual([]);
});
