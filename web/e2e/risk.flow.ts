import { expect, test, type Page, type TestInfo } from "@playwright/test";

async function register(page: Page) {
  await page.goto("/register");
  await page.getByLabel("邮箱").fill("risk-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator(".stream-on")).toHaveCount(1);
}

async function check(page: Page, info: TestInfo, name: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(name + ".png") });
}

test("preview tier and liquidation, then open and close a one-way cross position", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await register(page);
  await page.goto("/futures/BTCUSDT");
  const order = page.locator("#order");
  const activity = page.locator(".activity");
  const dialog = page.getByRole("dialog");
  await expect(page.locator(".stream-on")).toHaveCount(1);
  await order.getByLabel("保证金模式").selectOption("cross");
  await order.getByLabel("持仓模式").selectOption("one_way");
  await order.getByLabel("全仓杠杆").selectOption("5");
  await order.getByPlaceholder("0.00").fill("0.002");
  await expect(order.locator(".contract-funding")).toContainText("%");
  await order.getByRole("button", { name: "风险限额" }).click();
  await expect(dialog.locator("tbody tr")).toHaveCount(3);
  await dialog.getByRole("button", { name: "关闭", exact: true }).click();
  await order.getByRole("button", { name: "强平计算器" }).click();
  await dialog.getByLabel(/开仓价/).fill("50000");
  await dialog.getByLabel(/数量/).fill("0.2");
  await dialog.getByLabel(/开仓前可用余额/).fill("3000");
  await expect(dialog.locator("output")).toContainText("35,195.97");
  await check(page, info, "risk-calculator");
  await dialog.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(order.getByPlaceholder("0.00")).toHaveValue("0.002");
  await order.getByRole("button", { name: "模拟开多 BTC" }).click();
  await expect(activity.locator("tbody")).toContainText("全仓 · 单向");
  await expect(activity.getByRole("button", { name: "追加保证金" })).toHaveCount(0);
  await expect(activity.locator(".risk-monitor meter")).toHaveCount(1);
  await expect(order.getByLabel("持仓模式")).toBeDisabled();
  await order.getByRole("button", { name: "开空", exact: true }).click();
  await expect(order.getByRole("alert")).toContainText("反向");
  await check(page, info, "cross-margin");
  await page.goto("/wallet?tab=futures");
  await expect(activity.locator(".risk-monitor")).toContainText("全仓权益");
  await check(page, info, "risk-monitor");
  const close = activity.getByRole("button", { name: "平仓", exact: true });
  await close.click();
  await dialog.getByRole("button", { name: "确认平仓" }).click();
  await expect(close).toHaveCount(0);
  await expect(activity.locator(".risk-monitor meter")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("submit a spot OCO pair with one reservation and cancel it", async ({ page }, info) => {
  await register(page);
  const order = page.locator("#order");
  await order.getByRole("button", { name: "OCO", exact: true }).click();
  await order.getByLabel(/触发价格/).fill("2000000");
  await order.getByLabel(/委托价格/).fill("10000");
  await order.getByPlaceholder("0.00").fill("0.002");
  await check(page, info, "oco-order");
  await order.getByRole("button", { name: /OCO 买入 BTC/ }).click();
  const activity = page.locator(".activity");
  await expect(activity.locator("tbody tr")).toHaveCount(1);
  await expect(activity.locator("tbody")).toContainText("OCO");
  await page.reload();
  await activity.getByRole("button", { name: /当前委托/ }).click();
  await expect(activity.locator("tbody")).toContainText("OCO");
  await activity.getByRole("button", { name: "撤单" }).click();
  await expect(activity.locator("tbody tr")).toHaveCount(0);
  await expect(order.getByRole("link", { name: /10,000/ })).toBeVisible();
});
