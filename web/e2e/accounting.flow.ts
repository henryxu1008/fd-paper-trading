import { expect, test } from "@playwright/test";

test("reconcile practice funding, inspect a posting and export the daily statement", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("accounting-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator("#order")).toBeVisible();

  await page.goto("/wallet");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  for (const [name, value] of [["模拟充值", "300"], ["划转", "125"]]) {
    await button(name).click();
    await dialog.getByLabel(/金额/).fill(value);
    await dialog.getByRole("button", { name: "确认" + name }).click();
    await expect(dialog).toHaveCount(0);
  }
  await page.locator(".asset-links").getByRole("link", { name: "资金对账" }).click();
  await expect(page).toHaveURL(/\/accounting$/);
  await expect(page.getByRole("heading", { name: "账实相符" })).toBeVisible();
  const summary = page.locator(".acct-status");
  await expect(summary).toContainText("10,125");
  await expect(summary).toContainText("175");
  const reconcile = page.waitForResponse(r => r.url().endsWith("/exchange/accounting/reconcile"));
  await button("重新对账").click();
  const checked = await reconcile;
  expect(checked.status()).toBe(200);
  const data = await checked.json();
  expect(data.ok).toBe(true);
  await expect(summary).toContainText("#" + data.sequence);
  await page.getByLabel("流水号", { exact: true }).fill(String(data.sequence));
  await button("查流水").click();
  await expect(dialog).toContainText("转入交易账户");
  await dialog.getByRole("button", { name: "关闭" }).click();
  await button("每日结单").click();
  await expect(page.locator(".acct-report")).toContainText("未日结");
  const file = page.waitForEvent("download");
  await button("本页 CSV").click();
  expect((await file).suggestedFilename()).toMatch(/^fd-paper-statements-\d{4}-\d{2}-\d{2}\.csv$/);
  await button("查看快照").first().click();
  await expect(page.locator(".acct-snapshot")).toContainText("10,125");
  await expect(page.locator(".acct-snapshot")).toContainText("175");
  await button("返回日结").click();
  await button("分项核对").click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("accounting.png"), fullPage: true });
  const json = page.waitForEvent("download");
  await button("报告 JSON").click();
  expect((await json).suggestedFilename()).toBe("fd-paper-reconciliation-" + data.sequence + ".json");
  expect(errors).toEqual([]);
});
