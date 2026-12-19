import { expect, test } from "@playwright/test";

test("compare closed-window strategy runs and apply parameters without starting a plan", async ({ page }, info) => {
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("scan-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);

  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await page.goto("/strategies?tab=workshop");
  await page.getByLabel("快线周期", { exact: true }).fill("5, 10");
  await page.getByLabel("慢线周期", { exact: true }).fill("20, 30");
  await page.getByRole("button", { name: "扫描参数" }).click();
  const rows = page.locator(".scan-list article");
  await expect(rows).toHaveCount(4, { timeout: 15000 });
  await expect(page.getByText("样本内结果", { exact: true })).toBeVisible();
  await page.getByLabel("排序依据").selectOption("drawdown_pct");
  const target = rows.filter({ hasText: /5 \/ 20/ });
  await target.getByRole("button", { name: /查看权益曲线/ }).click();
  await expect(page.locator(".strategy-equity canvas").first()).toBeVisible();
  await expect(page.locator(".strategy-equity")).toContainText("5 / 20");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("workshop.png"), fullPage: true });
  const replay = page.waitForResponse(r => r.url().endsWith("/exchange/strategies/backtest") && r.status() === 200);
  await target.getByRole("button", { name: "应用参数" }).click();
  await replay;
  await expect(page.getByLabel("快线周期", { exact: true })).toHaveValue("5");
  await expect(page.getByLabel("慢线周期", { exact: true })).toHaveValue("20");
  await expect(page.getByRole("button", { name: "启动模拟交易" })).toBeEnabled();
  await page.getByRole("button", { name: /我的策略/ }).click();
  await expect(page.getByText("还没有运行中的策略。")).toBeVisible();
  expect(errors).toEqual([]);
});
