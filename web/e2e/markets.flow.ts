import { expect, test } from "@playwright/test";

test("screen quotes, compare heatmap and open a mover", async ({ page }, info) => {
  await page.goto("/markets");
  const screen = page.locator(".all-markets");
  await expect(screen.locator(".market-row")).toHaveCount(27);
  await screen.getByRole("button", { name: "加密货币" }).click();
  await screen.getByLabel("交易状态").selectOption("open");
  await expect(screen.locator(".market-row")).toHaveCount(10);
  await screen.getByRole("button", { name: "热力图" }).click();
  await expect(screen.locator(".heat-board a")).toHaveCount(10);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("heat.png") });
  await screen.getByLabel("搜索当前分类").fill("btc/usdt");
  await expect(screen.locator(".heat-board a")).toHaveCount(1);
  await screen.getByRole("button", { name: "异动排行" }).click();
  const link = screen.locator(".move-board a");
  await expect(link).toHaveCount(1);
  await expect(link).toContainText("BTC/USDT");
  await link.click();
  await expect(page).toHaveURL(/\/futures\/BTCUSDT$/);
});
