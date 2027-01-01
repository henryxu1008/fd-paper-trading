import { expect, test, type Page } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test.use({ serviceWorkers: "block" });
const endpoint = "/api/v1/exchange/mobile/quick";
const orders = "/api/v1/exchange/orders";
const editor = (page: Page) => page.getByRole("dialog", { name: "编辑快捷交易" });
const edit = (page: Page) => page.locator(".quick-title").getByRole("button", { name: "编辑" }).click();
const shot = async (page: Page, name: string) => {
  if (process.env.FD_QUICK_SHOTS) await page.screenshot({
    path: process.env.FD_QUICK_SHOTS + "/" + name + "-" + page.viewportSize()!.width + ".png",
    animations: "disabled", mask: [page.locator(".profile-trigger")],
  });
};

test("quick sizes only stage a spot order, preview freezes quantity and confirms once", async ({ page }, info) => {
  const sent: string[] = [];
  page.on("request", r => {
    if (r.method() === "POST" && r.url().endsWith(orders)) sent.push(r.postDataJSON().request_id);
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  const preferences = page.waitForResponse(r => r.url().endsWith(endpoint) && r.request().method() === "GET");
  await page.goto("/quick");
  expect(await (await preferences).json()).toMatchObject({ revision: 0, amounts: ["50", "100", "250"] });
  await expect(page).toHaveURL(/\/quick\/BTCUSDT$/);
  const ticket = page.locator("#order");
  const preview = ticket.getByRole("button", { name: "预览练习订单" });
  await expect(preview).toBeEnabled();
  await ticket.getByRole("button", { name: "100", exact: true }).click();
  const input = ticket.getByPlaceholder("0.00", { exact: true });
  await expect(input).toHaveValue("100");
  await shot(page, "trade");
  if (info.project.name !== "desktop") {
    await page.setViewportSize({ width: 320, height: 740 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await expect.poll(() => preview.evaluate(button => {
      const dock = document.querySelector(".mobile-dock")!.getBoundingClientRect();
      return button.getBoundingClientRect().bottom <= dock.top;
    })).toBe(true);
    await shot(page, "compact");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "分时图" }).click();
    await expect(page.locator("#quick-trend .chart-target canvas").first()).toBeVisible();
    await page.getByRole("button", { name: "分时图" }).click();
  }
  await preview.click();
  const review = page.getByRole("dialog", { name: "预览练习订单" });
  await expect(review).toContainText("BTCUSDT");
  await shot(page, "confirm");
  const quantity = await review.locator("dd").first().innerText();
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  await expect(review.getByRole("button", { name: "确认练习下单" })).toBeDisabled();
  await page.keyboard.press("Escape");
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(preview).toBeEnabled();
  await preview.click();
  await expect(review.locator("dd").first()).not.toHaveText("");
  expect(Number(quantity)).toBeGreaterThan(0);
  const frozen = await review.locator("dd").first().innerText();
  expect(sent).toHaveLength(0);
  const posted = page.waitForResponse(r => r.url().endsWith(orders) && r.request().method() === "POST");
  await review.getByRole("button", { name: "确认练习下单" }).click();
  const response = await posted;
  expect(response.ok()).toBe(true);
  expect(response.request().postDataJSON()).toMatchObject({ product: "spot", symbol: "BTCUSDT", side: "BUY", quantity: frozen });
  await expect(input).toHaveValue("");
  await expect(page.getByRole("link", { name: "查看最近一单" })).toBeVisible();
  await ticket.getByRole("button", { name: "卖出", exact: true }).click();
  await ticket.getByRole("button", { name: "50%" }).click();
  await preview.click();
  await expect(review).toContainText("卖出");
  await page.keyboard.press("Escape");
  await page.getByLabel("切换交易对").selectOption("ETHUSDT");
  await expect(input).toHaveValue("");
  await expect(ticket.getByRole("button", { name: "买入", exact: true })).toHaveAttribute("aria-pressed", "true");
  expect(sent).toHaveLength(1);
});

test("two devices keep drafts on conflict and reload only saved pairs and amounts", async ({ page, browser, baseURL }) => {
  const password = crypto.randomUUID();
  const account = await registerForExchange(page, "/register", password);
  const email = account.get("/api/v1/auth/register")!.request().postDataJSON().email;
  await page.goto("/quick");
  const secondary = await browser.newContext({ baseURL, viewport: { width: 375, height: 812 }, serviceWorkers: "block" });
  try {
    const other = await secondary.newPage();
    await other.goto("/quick");
    await other.getByLabel("邮箱", { exact: true }).fill(email);
    await other.getByLabel("密码", { exact: true }).fill(password);
    await other.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
    await expect(other).toHaveURL(/\/quick\/BTCUSDT$/);
    await edit(other);
    await editor(other).getByLabel("预算 1", { exact: true }).fill("35");
    await page.bringToFront();
    await edit(page);
    await editor(page).getByLabel("预算 1", { exact: true }).fill("100.0");
    await expect(editor(page).getByText("保存快捷设置")).toBeDisabled();
    await editor(page).getByLabel("预算 1", { exact: true }).fill("75.5");
    await editor(page).getByRole("button", { name: "设为默认 ETHUSDT" }).click();
    await shot(page, "presets");
    const saved = page.waitForResponse(r => r.url().endsWith(endpoint) && r.request().method() === "PUT");
    await editor(page).getByText("保存快捷设置").click();
    expect((await saved).ok()).toBe(true);
    await expect(editor(page)).toHaveCount(0);
    await expect(page).toHaveURL(/\/quick\/BTCUSDT$/);
    await expect(page.locator(".quick-amounts")).toContainText("75.5");
    await other.bringToFront();
    await other.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(editor(other).getByRole("alert")).toContainText("其他设备已更新设置");
    await expect(editor(other).getByLabel("预算 1", { exact: true })).toHaveValue("35");
    await editor(other).getByText("载入最新设置").click();
    await expect(editor(other).getByLabel("预算 1", { exact: true })).toHaveValue("75.5");
    await other.keyboard.press("Escape");
    await other.goto("/quick");
    await expect(other).toHaveURL(/\/quick\/ETHUSDT$/);
    await expect(other.locator(".quick-amounts")).toContainText("75.5");
    await expect(other.locator("#order input")).toHaveValue("");
  } finally { await secondary.close(); }
});

test("native shortcut uses an allowlisted SPA destination and alerts do not submit orders", async ({ page }) => {
  await page.addInitScript(() => {
    Object.assign(window, { fdPaperNavigation: { postMessage: () => { document.documentElement.dataset.bridge = "ready"; } } });
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  const posts: string[] = [];
  page.on("request", r => { if (r.method() === "POST" && r.url().endsWith(orders)) posts.push(r.url()); });
  await expect(page.locator("html")).toHaveAttribute("data-bridge", "ready");
  await expect(page.evaluate(() => window.fdPaperNavigate?.("quick?side=sell"))).resolves.toBe(false);
  await page.evaluate(() => window.fdPaperNavigate?.("quick"));
  const alerts = page.locator(".quick-price-alert");
  await alerts.getByRole("button", { name: "价格提醒" }).click();
  await alerts.getByRole("button", { name: "+5%" }).click();
  await alerts.getByRole("button", { name: "创建提醒" }).click();
  const remove = alerts.getByRole("button", { name: /删除提醒 BTC/ });
  await expect(remove).toBeVisible();
  await expect(remove).toBeEnabled();
  await alerts.scrollIntoViewIfNeeded();
  await shot(page, "alerts");
  await remove.click();
  await expect(remove).toHaveCount(0);
  await page.evaluate(() => window.fdPaperNavigate?.("messages"));
  await expect(page).toHaveURL(/\/messages$/);
  expect(posts).toHaveLength(0);
});

test("native navigation keeps an unconfirmed quick order pending across disconnect and reconnect", async ({ page }) => {
  await page.addInitScript(() => {
    Object.assign(window, { fdPaperNavigation: { postMessage: () => undefined } });
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  const sent: string[] = [];
  let online = false;
  const checks = "/api/v1/exchange/commands/";
  await page.route(url => url.pathname === orders, async route => {
    if (route.request().method() !== "POST") return route.continue();
    sent.push(route.request().postDataJSON().request_id);
    expect((await route.fetch()).ok()).toBe(true);
    await route.abort("failed");
  });
  await page.route(url => url.pathname.startsWith(checks), route =>
    online ? route.continue() : route.abort("failed"));
  await page.goto("/quick");
  await page.locator(".quick-amounts").getByText("100", { exact: true }).click();
  await page.getByRole("button", { name: "预览练习订单" }).click();
  await page.getByRole("button", { name: "确认练习下单" }).click();
  const pending = page.getByRole("region", { name: "原请求核对" });
  await expect(pending).toBeVisible();
  expect(sent).toHaveLength(1);
  await page.evaluate(() => window.fdPaperNavigate?.("messages"));
  await expect(page).toHaveURL(/\/messages$/);
  await expect(pending).toContainText(sent[0]);
  await page.evaluate(() => window.fdPaperNavigate?.("quick"));
  await expect(page.locator("#order").getByRole("button", { name: "结果待核对" })).toBeDisabled();
  await page.evaluate(() => window.dispatchEvent(new Event("offline")));
  await expect(pending).toContainText("等待恢复连接");
  const recovered = page.waitForResponse(response =>
    response.url().endsWith(checks + sent[0]) && response.request().method() === "GET" && response.ok());
  online = true;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  expect(await (await recovered).json()).toMatchObject({ request_id: sent[0], result: { replayed: true } });
  await expect(pending).toHaveCount(0);
  await expect(page.getByRole("button", { name: "预览练习订单" })).toBeEnabled();
  expect(sent).toHaveLength(1);
});
