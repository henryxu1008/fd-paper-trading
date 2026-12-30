import { expect, test, type Locator } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

// WebKit and desktop Chromium don't both expose a constructible Touch.
async function swipe(rail: Locator, dx: number, dy = 0, cancel = false) {
  await rail.evaluate((element, { dx, dy, cancel }) => {
    const rect = element.getBoundingClientRect();
    function touch(type: string, x: number, y: number, end = false) {
      const point = { identifier: 1, target: element, clientX: rect.left + x + 16, clientY: rect.top + y + 16 };
      element.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), {
        touches: end ? [] : [point], changedTouches: [point],
      }));
    }
    touch("touchstart", 0, 0);
    touch("touchmove", dx, dy);
    if (cancel) touch("touchcancel", dx, dy, true);
    touch("touchend", dx, dy, true);
  }, { dx, dy, cancel });
}

test("swipes require fresh confirmation and the dock preserves the chosen direction", async ({ page, context }, info) => {
  const orders: unknown[] = [];
  const endpoint = "/api/v1/exchange/orders";
  page.on("request", request => {
    if (request.method() === "POST" && request.url().endsWith(endpoint)) orders.push(request.postDataJSON());
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/mobile");
  const setting = page.getByRole("checkbox", { name: "启用滑动和订单预览" });
  await expect(setting).not.toBeChecked();
  // Activate the same skip link exposed to keyboard and switch-control users.
  const skip = page.getByRole("link", { name: "跳到主要内容" });
  await skip.focus();
  await skip.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  const dock = page.locator(".mobile-dock");
  if (info.project.use.isMobile) {
    await expect(page.getByRole("button", { name: "安装 FD Paper" })).toBeVisible();
    await expect(page.getByText("断网提示页已就绪", { exact: false })).toBeVisible();
  }
  await setting.check();
  await expect(setting).toBeChecked();
  if (info.project.use.isMobile) await expect(dock).toBeVisible();
  await page.locator(".device-page").getByRole("link", { name: "现货交易" }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT#order$/);

  const ticket = page.locator("#order");
  const rail = ticket.locator(".swipe-rail");
  const size = ticket.getByPlaceholder("0.00", { exact: true });
  const preview = ticket.getByRole("button", { name: "预览模拟订单" });
  const dialog = page.getByRole("dialog", { name: "预览模拟订单" });
  await size.fill("0.01");
  if (info.project.use.isMobile) {
    await expect(dock).toBeHidden();
    await expect(size).toHaveCSS("font-size", "16px");
    await size.blur();
    await expect(dock).toBeVisible();
    await expect(size).toHaveValue("0.01");
  }
  await expect(preview).toBeEnabled();
  await rail.scrollIntoViewIfNeeded();
  await swipe(rail, 30);
  await expect(dialog).toHaveCount(0);
  await swipe(rail, 120, 52);
  await expect(dialog).toHaveCount(0);
  await swipe(rail, 120, 0, true);
  await expect(dialog).toHaveCount(0);
  await swipe(rail, 120);
  await expect(dialog.getByText("0.01", { exact: true })).toBeVisible();
  await expect(dialog).toHaveAccessibleDescription(/BTCUSDT.*数量 0\.01.*标记价/);
  expect(orders).toHaveLength(0);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("mobile.png") });

  await context.setOffline(true);
  try {
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await expect(page.locator(".offline")).toContainText("当前离线");
    await expect(dialog).toHaveCount(0);
    await expect(preview).toBeDisabled();
    await swipe(rail, 120);
    await expect(dialog).toHaveCount(0);
  } finally {
    await context.setOffline(false);
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
  }
  await expect(preview).toBeEnabled({ timeout: 15000 });
  await expect(dialog).toHaveCount(0);
  await size.fill("0.01");
  await preview.click();
  await expect(dialog.getByText("0.01", { exact: true })).toBeVisible();
  expect(orders).toHaveLength(0);
  const result = page.waitForResponse(r => r.url().endsWith(endpoint) && r.request().method() === "POST");
  await dialog.getByRole("button", { name: "确认模拟下单" }).click();
  expect((await result).ok()).toBeTruthy();
  await expect(dialog).toHaveCount(0);
  expect(orders).toEqual([expect.objectContaining({ symbol: "BTCUSDT", quantity: "0.01", request_id: expect.any(String) })]);

  if (info.project.use.isMobile) {
    const trade = page.getByRole("navigation", { name: "快捷导航" }).getByRole("link", { name: "交易" });
    for (const [product, side, down, up] of [
      ["futures", "short", "开空", "开多"], ["options", "put", "看跌", "看涨"],
    ]) {
      const url = "/" + product + "/BTCUSDT?tf=1h&side=" + side + "#order";
      await page.goto(url);
      const chosen = ticket.getByRole("button", { name: down, exact: true });
      await expect(chosen).toHaveAttribute("aria-pressed", "true");
      await size.fill("0.001");
      // Close the mobile keyboard. The dock is hidden while a field has focus.
      await size.blur();
      await expect(trade).toHaveAttribute("href", url);
      await trade.click();
      await expect(page).toHaveURL(url);
      await expect(chosen).toHaveAttribute("aria-pressed", "true");
      await expect(size).toHaveValue("0.001");
      await ticket.getByRole("button", { name: up, exact: true }).click();
      await expect(size).toHaveValue("");
      await preview.click();
      await expect(size).toHaveAttribute("aria-invalid", "true");
      await expect(ticket.getByRole("alert")).toContainText("请输入正数");
      await expect(dialog).toHaveCount(0);
    }
    expect(orders).toHaveLength(1);
  }
});
