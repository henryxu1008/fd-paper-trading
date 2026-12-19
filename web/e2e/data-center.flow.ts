import { expect, test } from "@playwright/test";

test("inspect venue status and reuse a closed interval for CSV", async ({ page }, info) => {
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("archive-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  // Let the lazy login destination load before navigating away. WebKit
  // reports aborted stylesheet requests as page errors.
  await expect(page.locator("#order")).toBeVisible();
  await page.goto("/markets");
  await page.locator(".market-title").getByRole("link", { name: "数据中心" }).click();
  const monitor = page.locator(".monitor-rows");
  await expect(monitor.getByRole("button")).toHaveCount(27);
  await page.getByLabel("筛选品种").fill("ETHUSDT");
  await monitor.getByRole("button", { name: /ETH\/USDT/ }).click();
  await expect(page.locator(".data-metrics")).toContainText("ETH/USDT");
  await expect(page.locator(".data-metrics")).toContainText("标记价");
  const interval = page.getByRole("combobox", { name: "周期", exact: true });
  await interval.selectOption("1m");
  const submit = page.getByRole("button", { name: "查询并归档" });
  await expect(submit).toBeDisabled();
  await interval.selectOption("1h");
  await page.getByRole("button", { name: "5天", exact: true }).click();
  await submit.click();
  await expect(page.locator(".archive-stats")).toContainText("120 / 120", { timeout: 20000 });
  await expect(page.locator(".archive-chart canvas").first()).toBeVisible();
  await submit.click();
  await expect(page.locator(".archive-stats span").filter({ hasText: "复用缓存" })).toContainText("120");
  await page.getByLabel("筛选品种").clear();
  await expect(page.locator(".monitor-rows button")).toHaveCount(27);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("data.png"), fullPage: true });
  const file = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出 CSV" }).click();
  expect((await file).suggestedFilename()).toContain("local_synthetic-ETHUSDT-1h");
  await page.locator(".data-center").getByRole("link", { name: "量化回测" }).click();
  await expect(page).toHaveURL(/\/research$/);
  expect(errors).toEqual([]);
});
