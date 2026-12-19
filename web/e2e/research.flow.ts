import { expect, test } from "@playwright/test";

test("save a walk-forward portfolio, compare versions and replay one market without funding", async ({ page }, info) => {
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("research-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));

  await page.goto("/strategies");
  await page.locator(".strategy-links").getByRole("link", { name: "专业量化回测" }).click();
  await page.getByRole("button", { name: "ETHUSDT", exact: true }).click();
  await page.getByLabel("快线周期", { exact: true }).fill("5,10");
  await page.getByRole("button", { name: "运行并保存" }).click();
  await expect(page.getByRole("heading", { name: "样本外结果" })).toBeVisible({ timeout: 20000 });
  await expect(page.locator(".research-chart canvas").first()).toBeVisible();
  await expect(page.locator(".research-months dt").first()).toBeVisible();
  await page.getByRole("button", { name: "回撤 · %" }).click();
  await expect(page.locator(".research-chart canvas").first()).toBeVisible();
  await page.getByRole("button", { name: "参数优化" }).click();
  await expect(page.locator(".research-output .records").first().locator("tbody tr")).toHaveCount(4);
  await page.getByRole("button", { name: "成交偏差" }).click();
  await expect(page.getByText("0 / 0", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "样本内", exact: true }).click();
  await page.getByRole("button", { name: "运行并保存" }).click();
  await expect(page.getByRole("heading", { name: "样本内结果" })).toBeVisible({ timeout: 15000 });
  await page.reload();
  await page.getByLabel("对比报告").selectOption({ index: 1 });
  await expect(page.getByText("下方第二行显示对比值")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("research.png"), fullPage: true });

  await page.getByLabel("模拟交易对").selectOption("ETHUSDT");
  const replay = page.waitForResponse(r => r.url().endsWith("/exchange/strategies/backtest") && r.status() === 200);
  await page.getByRole("link", { name: "带入策略中心" }).click();
  await replay;
  await expect(page.getByRole("combobox", { name: "交易对", exact: true })).toHaveValue("ETHUSDT");
  await expect(page.getByLabel(/策略预算/)).toHaveValue("500");
  await expect(page.getByRole("button", { name: "启动模拟交易" })).toBeEnabled();
  await page.getByRole("button", { name: /我的策略/ }).click();
  await expect(page.getByText("还没有运行中的策略。")).toBeVisible();
  expect(errors).toEqual([]);
});
