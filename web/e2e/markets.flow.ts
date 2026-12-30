import { expect, test } from "@playwright/test";

test("screen quotes, compare heatmap and open a mover", async ({ page }, info) => {
  await page.goto("/markets");
  const screen = page.locator(".all-markets");
  await expect(screen.locator(".market-row")).toHaveCount(27);
  await screen.getByRole("button", { name: "加密货币" }).click();
  const filter = screen.getByRole("button", { name: "筛选行情" });
  if (info.project.use.isMobile) {
    await expect(screen.getByLabel("交易状态")).toBeHidden();
    await filter.click();
  }
  await screen.getByLabel("交易状态").selectOption("open");
  if (info.project.use.isMobile) {
    await filter.click();
    await expect(filter).toHaveText("1");
    await expect(screen.getByLabel("交易状态")).toBeHidden();
  }
  const products = screen.getByRole("radiogroup", { name: "打开交易产品" });
  await products.getByLabel("现货").click();
  await expect(products.getByLabel("现货")).toBeChecked();
  await expect(screen.locator(".market-row a").first()).toHaveAttribute("href", /^\/trade\//);
  await expect(screen.locator(".market-row")).toHaveCount(10);
  await screen.getByRole("button", { name: "热力图" }).click();
  await expect(screen.locator(".heat-board a")).toHaveCount(10);
  await expect(screen.locator(".heat-board a").first()).toHaveAttribute("href", /^\/trade\//);
  await products.getByLabel("现货").press("ArrowRight");
  await expect(products.getByLabel("永续合约")).toBeChecked();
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
  const example = page.getByRole("region", { name: "模拟订单示例" });
  await expect(example.getByLabel(/示例数量/)).toHaveAttribute("readonly", "");
  await expect(example.locator("form,button[type=submit]")).toHaveCount(0);
  await example.getByRole("link", { name: "开空" }).click();
  await expect(page).toHaveURL(/side=short/);
  await expect(example.getByRole("link", { name: "开空" })).toHaveAttribute("aria-current", "true");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
});
