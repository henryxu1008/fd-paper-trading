import { expect, test, type Locator } from "@playwright/test";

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

test("swipes preview only and reconnecting requires a new confirmation", async ({ page, context }, info) => {
  const orders: unknown[] = [];
  const endpoint = "/api/v1/exchange/orders";
  page.on("request", request => {
    if (request.method() === "POST" && request.url().endsWith(endpoint)) orders.push(request.postDataJSON());
  });
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("device-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await page.goto("/mobile");
  const setting = page.getByRole("checkbox", { name: "启用滑动和订单预览" });
  await expect(setting).not.toBeChecked();
  await setting.check();
  await expect(setting).toBeChecked();
  await page.locator(".device-page").getByRole("link", { name: "现货交易" }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT#order$/);

  const ticket = page.locator("#order");
  const rail = ticket.locator(".swipe-rail");
  const size = ticket.getByPlaceholder("0.00", { exact: true });
  const preview = ticket.getByRole("button", { name: "预览模拟订单" });
  const dialog = page.getByRole("dialog", { name: "预览模拟订单" });
  await size.fill("0.01");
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
  expect(orders).toHaveLength(0);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("mobile.png") });

  await context.setOffline(true);
  try {
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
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
});
