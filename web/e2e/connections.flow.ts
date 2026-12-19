import { expect, test, type Response } from "@playwright/test";
import type { Snapshot } from "../src/exchange/connectionOrders";

// Ensure the browser sends all fixture traffic through Playwright, including in WebKit.
test.use({ serviceWorkers: "block" });

test("guard exchange test orders behind configuration and verify the external venue receipt", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", e => errors.push(e));
  const password = crypto.randomUUID();
  const base = "/api/v1/exchange/connections";
  const calls: string[] = [];
  // Keep registration, login and the first protected read on the real server.
  await page.goto("/connections");
  await page.getByRole("link", { name: "去注册" }).click();
  await expect(page).toHaveURL(/\/register$/);
  // BrowserRouter updates the URL before the transition has replaced the
  // login form. Both forms have email and password fields.
  const form = page.locator(".auth-form").filter({
    has: page.getByRole("heading", { name: "注册账户", exact: true }),
  });
  await expect(form).toBeVisible();
  const email = "simulate-" + crypto.randomUUID() + "@example.invalid";
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await expect(form.getByLabel("邮箱", { exact: true })).toHaveValue(email);
  const responses = new Map<string, Response>();
  page.on("response", response => responses.set(new URL(response.url()).pathname, response));
  await form.getByRole("button", { name: "注册", exact: true }).click();
  await expect.poll(() => responses.get("/api/v1/auth/register")?.status()).toBe(201);
  await expect.poll(() => responses.get("/api/v1/auth/login")?.status()).toBe(200);
  await expect(page).toHaveURL(/\/connections$/);
  const panel = page.locator(".connections-page");
  const button = (name: string) => panel.getByRole("button", { name, exact: true });
  const width = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);
  await expect.poll(() => responses.get(base)?.status()).toBe(200);
  const user = await responses.get("/api/v1/auth/register")!.json();
  await expect(panel.getByText("FD_SANDBOX_BINANCE_OWNER=" + user.id)).toBeVisible();
  await expect(button("核对模拟委托")).toHaveCount(0);
  await panel.getByRole("button", { name: /OKX Demo/ }).click();
  await expect(panel.getByText("FD_SANDBOX_OKX_PASSPHRASE")).toBeVisible();
  await width();

  // Simulate a configured exchange within this browser only. No venue
  // credentials or exchange network access are required for this flow.
  const fixture: Snapshot = await responses.get(base)!.json();
  const okx = fixture.connections.find(c => c.venue === "okx")!;
  okx.configured = okx.enabled = true;
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice(base.length);
    if (request.method() === "GET" && !path) return route.fulfill({ json: fixture });
    calls.push(path);
    if (path === "/okx/check") return route.fulfill({ json: { ok: true } });
    const fields = request.postDataJSON();
    if (path === "/okx/orders" && fields.current_password === password) {
      const { request_id, quantity, price, side, symbol } = fields;
      fixture.orders = [{ request_id, quantity, price, side, symbol, venue: "okx", status: "open",
        filled: "0", venue_order_id: "98765", client_id: "FDfixture", created_at: 1800000000, updated_at: 1800000000 }];
    } else if (path.endsWith("/cancel") && fields.current_password === password) fixture.orders[0].status = "cancel_pending";
    else if (path.endsWith("/refresh")) fixture.orders[0].status = "canceled";
    else return route.abort();
    return route.fulfill({ json: fixture.orders[0] });
  });
  await button("重新加载记录").click();
  await button("测试连接").click();
  await expect(panel.getByText(/模拟账户验证通过/)).toBeVisible();
  await panel.getByLabel("交易对").selectOption("ETHUSDT");
  await panel.getByLabel("方向").selectOption("SELL");
  await panel.getByLabel("委托价格 (USDT)").fill("3100.01");
  await panel.getByLabel("数量 (ETH)").fill("0.01");
  await button("核对模拟委托").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("OKX Demo");
  await expect(dialog).toContainText("31.0001 USDT");
  expect(calls).toEqual(["/okx/check"]);
  const confirm = async (name: string) => {
    await dialog.getByLabel("当前密码").fill(password);
    await dialog.getByRole("button", { name }).click();
    await expect(dialog).toHaveCount(0);
  };
  await confirm("确认模拟下单");
  const orders = page.locator(".venue-orders");
  await expect(orders).toContainText("已受理");
  await orders.locator("summary").click();
  await expect(orders).toContainText("FDfixture");
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("connections.png"), fullPage: true });
  await button("申请撤单").click();
  await confirm("确认申请撤单");
  await expect(orders).toContainText("撤单待确认");
  await button("核对状态").click();
  await expect(orders).toContainText("已撤销");
  const id = "/okx/orders/" + fixture.orders[0].request_id;
  expect(calls).toEqual(["/okx/check", "/okx/orders", id + "/cancel", id + "/refresh"]);
  expect(errors).toEqual([]);
});
