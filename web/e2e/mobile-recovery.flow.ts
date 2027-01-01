import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

// Keep interception in Playwright. WebKit can otherwise deliver the response via the service worker.
test.use({ serviceWorkers: "block" });

test("disables paper submission if cross-tab coordination is unavailable", async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(navigator, "locks", { value: undefined }));
  const sent: string[] = [];
  page.on("request", req => {
    if (req.method() === "POST" && req.url().endsWith("/exchange/orders")) sent.push(req.url());
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  await expect(page.getByText(/已暂停练习操作/)).toBeVisible();
  const ticket = page.locator("#order");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.0001");
  await expect(ticket.getByRole("button", { name: "练习买入 BTC" })).toBeDisabled();
  expect(sent).toHaveLength(0);
});

test("recovers a committed paper order after a lost response and never sends it twice", async ({ page }) => {
  await registerForExchange(page, "/register", crypto.randomUUID());
  const orders = "/api/v1/exchange/orders", checks = "/api/v1/exchange/commands/";
  const sent: string[] = [];
  let connected = false, reference = "";
  await page.route(url => url.pathname === orders, async route => {
    if (route.request().method() !== "POST") return route.continue();
    sent.push(route.request().postDataJSON().request_id);
    const response = await route.fetch();
    expect(response.ok()).toBeTruthy();
    reference = (await response.json()).id;
    await route.abort("failed");
  });
  await page.route(url => url.pathname.startsWith(checks), route => connected ? route.continue() : route.abort("failed"));
  const ticket = page.locator("#order");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.0001");
  await ticket.getByRole("button", { name: "练习买入 BTC" }).click();
  await expect.poll(() => sent.length).toBe(1);
  const recovery = page.getByRole("region", { name: "原请求核对" });
  await expect(recovery).toContainText("原操作不会自动重发");
  expect(sent).toHaveLength(1);
  await expect(recovery).toContainText(sent[0]);
  await page.reload();
  await expect(recovery).toContainText(sent[0]);
  await expect(ticket.getByRole("button", { name: "结果待核对" })).toBeDisabled();
  await page.evaluate(() => window.dispatchEvent(new Event("offline")));
  await expect(recovery.getByRole("status")).toContainText("等待恢复连接");
  expect(await recovery.evaluate(panel => {
    const header = document.querySelector(".site-header")!.getBoundingClientRect();
    return panel.getBoundingClientRect().bottom <= header.top && !document.querySelector(".offline");
  })).toBe(true);
  const checked = page.waitForResponse(r => r.request().method() === "GET" && r.url().endsWith(checks + sent[0]) && r.ok());
  connected = true;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  expect(await (await checked).json()).toMatchObject({
    request_id: sent[0], result: { id: reference, replayed: true },
  });
  await expect(recovery).toHaveCount(0);
  await expect(ticket.getByRole("button", { name: "练习买入 BTC" })).toBeEnabled();
  expect(sent).toHaveLength(1);
});

test("four empty reads never unlock a ticket and only an acknowledged closure enables a fresh order", async ({ page }) => {
  await registerForExchange(page, "/register", crypto.randomUUID());
  if (page.viewportSize()!.width < 700) await page.setViewportSize({ width: 320, height: 812 });
  const orders = "/api/v1/exchange/orders", checks = "/api/v1/exchange/commands/";
  let sent = 0, reads = 0, attempts = 0, original = "";
  await page.route(url => url.pathname === orders, async route => {
    if (route.request().method() !== "POST") return route.continue();
    original = route.request().postDataJSON().request_id;
    sent++;
    return route.abort("failed");
  });
  await page.route(url => url.pathname.startsWith(checks), async route => {
    if (route.request().method() === "GET") {
      reads++;
      return route.continue();
    }
    expect(new URL(route.request().url()).pathname).toBe(checks + original + "/resolve");
    if (++attempts === 1) return route.fulfill({ status: 409, json: { error: { code: "command_pending" } } });
    return route.continue();
  });
  const ticket = page.locator("#order");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.001");
  await ticket.getByRole("button", { name: "练习买入 BTC" }).click();
  const panel = page.getByRole("region", { name: "原请求核对" });
  await expect(panel.getByText("已核对流水")).toBeVisible();
  for (let i = 1; i <= 3; i++) {
    await panel.getByRole("button", { name: "核对原请求" }).click();
    await expect.poll(() => reads).toBeGreaterThan(i);
  }
  for (let i = 0; i < 2; i++) {
    await expect(ticket.getByRole("button", { name: "结果待核对" })).toBeDisabled();
    await panel.getByText("已核对流水").click();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await panel.getByText("确认解除").click();
    if (!i) await expect(panel).toContainText("仍待核对");
  }
  await expect(panel).toHaveCount(0);
  await expect(ticket.getByRole("button", { name: "练习买入 BTC" })).toBeEnabled();
  expect(attempts).toBe(2);
  expect(sent).toBe(1);
});
