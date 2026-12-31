import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import type { Snapshot } from "../src/exchange/connectionOrders";

test.use({ serviceWorkers: "block" });

test("separates public OKX preview, demo confirmation, recovery and release evidence", async ({ page }, info) => {
  const password = crypto.randomUUID();
  const base = "/api/v1/exchange/connections";
  const path = "/okx/rehearsals/";
  const responses = await registerForExchange(page, "/connections", password);
  await expect.poll(() => responses.get(base)?.status()).toBe(200);
  const fixture: Snapshot = await responses.get(base)!.json();
  const okx = fixture.connections.find(c => c.venue === "okx")!;
  const id = crypto.randomUUID();
  const calls: string[] = [];
  const errors: Error[] = [];
  page.on("pageerror", e => errors.push(e));
  // Never send test commands to an exchange. Only the first protected GET and the report hit the local server.
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const request = route.request(), suffix = new URL(request.url()).pathname.slice(base.length);
    if (request.method() === "GET" && !suffix) return route.fulfill({ json: fixture });
    calls.push(suffix);
    const fields = request.postDataJSON();
    const now = Math.floor(Date.now() / 1000);
    if (suffix === path + "preview" && fields.symbol === (okx.enabled ? "SOLUSDT" : "BTCUSDT")
      && Object.keys(fields).length === 1) return route.fulfill({ json: {
      stage: okx.enabled ? "ready" : "missing", review_id: okx.enabled ? id : null,
      market: { site: fixture.okx_site, symbol: fields.symbol, side: "BUY", bid: "50000", ask: "50000.1", tick: "0.1", step: "0.00000001",
        skew_ms: -12, minimum: "0.00002", price: "49000", quantity: "0.00005", value: "2.45", expires_at: now + 60 },
    } });
    if (fields.current_password !== password) return route.abort();
    if (suffix === path + id + "/run" && fields.confirmation === "OKX DEMO" && Object.keys(fields).length === 2) {
      fixture.okx_rehearsal = {
        site: fixture.okx_site ?? "global", symbol: "SOLUSDT",
        request_id: id, started_at: now, observed_at: now, cancel_at: null, finished_at: null, expires_at: null,
        price: "49000", quantity: "0.00005", filled: "0", result: "pending", status: "open",
      };
    } else if (suffix === path + id + "/resume" && fixture.okx_rehearsal && Object.keys(fields).length === 1) {
      fixture.okx_rehearsal = { ...fixture.okx_rehearsal, result: "passed", status: "canceled",
        cancel_at: now, finished_at: now, expires_at: now + 2592000 };
    } else return route.abort();
    return route.fulfill({ json: fixture.okx_rehearsal });
  });
  await page.goto("/connections?venue=okx");
  const panel = page.locator(".demo-rehearsal");
  const click = (name: string) => panel.getByRole("button", { name, exact: true }).click();
  const width = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);
  await click("运行预检");
  await expect(panel).toContainText("仅完成公开接口检查");
  await expect(panel.getByText("核对演练委托")).toHaveCount(0);
  await width();

  fixture.okx_site = "us";
  okx.adapter = { environment: "demo", site: "us", rest_host: "us.okx.com",
    spot_symbols: ["ETHUSDT", "SOLUSDT"], products: ["spot"] };
  okx.stream = { phase: "live", updates: 4, reconnects: 0, synced_at: Math.floor(Date.now() / 1000) };
  okx.configured = okx.enabled = true;
  await page.getByRole("button", { name: "重新加载记录" }).click();
  await expect(page.getByRole("button", { name: "测试连接" })).toBeVisible();
  await expect(page.getByText("私有推送 · 已连接并核对")).toBeVisible();
  await panel.getByLabel("演练交易对").selectOption("SOLUSDT");
  await click("运行预检");
  await expect(panel).toContainText("2.45 USDT");
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("preview.png"), fullPage: true });
  await click("核对演练委托");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("SOL/USDT · Post Only");
  await expect(dialog).toContainText("US / AU · us.okx.com");
  const submit = dialog.getByRole("button", { name: "确认提交测试委托" });
  await dialog.getByLabel("当前密码").fill(password);
  await dialog.getByLabel(/手动输入/).fill("OKX DEMO ");
  await expect(submit).toBeDisabled();
  expect(calls).toEqual([path + "preview", path + "preview"]);
  await dialog.getByLabel(/手动输入/).fill("OKX DEMO");
  await submit.click();
  await expect(dialog).toHaveCount(0);
  await expect(panel).toContainText("尚未确认终态");
  await expect(panel.getByText("运行预检")).toHaveCount(0);
  await click("继续核对与撤单");
  await expect(dialog).toContainText(id);
  await dialog.getByLabel("当前密码").fill(password);
  await dialog.getByRole("button", { name: "继续核对与撤单" }).click();
  await expect(panel).toContainText("演练通过");
  await expect(panel.locator(".demo-receipt")).toContainText("US / AU · us.okx.com");
  await expect(panel).toContainText("验收有效至");
  await expect(panel.locator(".demo-receipt")).toContainText("0.00005 SOL");
  expect(calls.slice(2)).toEqual([path + id + "/run", path + id + "/resume"]);
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("rehearsal.png"), fullPage: true });
  await panel.getByRole("link", { name: "查看发布验收" }).click();
  await expect(page).toHaveURL(/\/venues\?tab=checks$/);
  const report = page.getByRole("button", { name: "导出脱敏验收记录" });
  await expect(report).toBeVisible();
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/v1/exchange/venues/release-report")), report.click(),
  ]);
  expect(response.status()).toBe(200);
  expect(response.headers()["cache-control"]).toContain("no-store");
  // The server has no demo receipt. A browser-only green badge cannot create evidence.
  expect(await response.json()).toMatchObject({ accounts: [], okx_demo: null });
  await width();
  expect(errors).toEqual([]);
});

// Opt in locally to exercise the real public routes. Normal CI has no exchange dependency.
if (process.env.FD_OKX_PUBLIC_PROBE === "1") {
  test("checks OKX public demo reachability through the real browser and server", async ({ page }, info) => {
    const base = "/api/v1/exchange/connections";
    const responses = await registerForExchange(page, "/connections", crypto.randomUUID());
    await expect.poll(() => responses.get(base)?.status()).toBe(200);
    const account: Snapshot = await responses.get(base)!.json();
    expect(account.connections.find(c => c.venue === "okx")).toMatchObject({ configured: false, enabled: false });
    await page.getByRole("button", { name: /OKX Demo/ }).click();
    const panel = page.locator(".demo-rehearsal");
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith(base + "/okx/rehearsals/preview")),
      panel.getByRole("button", { name: "运行预检" }).click(),
    ]);
    expect(response.status()).toBe(200);
    const data = await response.json();
    expect(data).toMatchObject({ stage: "missing", review_id: null, market: { symbol: "BTCUSDT", side: "BUY" } });
    expect(Number(data.market.value)).toBeGreaterThan(0);
    expect(Number(data.market.value)).toBeLessThanOrEqual(10);
    await expect(panel).toContainText("仅完成公开接口检查");
    await expect(panel.getByText("核对演练委托")).toHaveCount(0);
    if (process.env.FD_EXCHANGE_CAPTURE) await panel.screenshot({ path: info.outputPath("public-okx.png") });
  });
}
