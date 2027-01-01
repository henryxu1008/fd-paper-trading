import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";

async function exportCsv(page: Page, report: "orders" | "review") {
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出 CSV" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toBe("fd-paper-" + report + ".csv");
  expect(await file.failure()).toBeNull();
  return readFile(await file.path(), "utf8");
}

test("trace a closed position from its filtered order to the daily review and export both", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  const checkWidth = async () => {
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  };
  // Use the real return path. A hard navigation after registration can abort
  // the terminal's stylesheet or initial account requests in WebKit.
  await page.goto("/futures/BTCUSDT#order");
  await page.locator('#order a[href="/register"]').click();
  await page.getByLabel("邮箱").fill("review-" + crypto.randomUUID() + "@example.com");
  await page.getByLabel("密码").fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册" }).click();
  await expect(page).toHaveURL(/\/futures\/BTCUSDT/);
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
  const order = page.locator("#order");
  await order.getByRole("button", { name: "市价单" }).click();
  await order.getByPlaceholder("0.00").fill("0.002");
  await order.getByRole("button", { name: "开多 BTC" }).click();
  const close = page.locator(".activity").getByRole("button", { name: "平仓", exact: true });
  await close.click();
  await page.getByRole("dialog").getByRole("button", { name: "确认平仓" }).click();
  await expect(close).toHaveCount(0);

  await page.getByRole("button", { name: "账户菜单" }).click();
  await page.locator(".user-menu").getByRole("link", { name: "订单中心" }).click();
  if (info.project.use.isMobile) await page.getByRole("button", { name: /筛选条件/ }).click();
  await page.getByRole("combobox", { name: "订单来源" }).selectOption("copy");
  await expect(page.locator(".order-list")).toContainText("暂无记录");
  await page.getByRole("combobox", { name: "订单来源" }).selectOption("manual");
  await page.getByRole("combobox", { name: "交易产品" }).selectOption("futures");
  await page.getByRole("combobox", { name: "订单状态" }).selectOption("CLOSED");
  await expect(page).toHaveURL(url => url.pathname === "/orders" && url.searchParams.get("source") === "manual" &&
    url.searchParams.get("product") === "futures" && url.searchParams.get("status") === "CLOSED");
  await expect(page.getByRole("combobox", { name: "订单来源" })).toHaveValue("manual");
  await expect(page.getByRole("combobox", { name: "交易产品" })).toHaveValue("futures");
  await expect(page.locator(".order-list tbody")).toContainText("已平仓");
  await checkWidth();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("orders.png") });
  await page.locator(".order-list").getByRole("button", { name: "详情" }).click();
  const details = page.getByRole("dialog", { name: "订单详情" });
  await expect(details).toContainText("0.002 / 0.002");
  await details.getByRole("button", { name: /合约平仓/ }).click();
  const event = page.locator(".entry-detail");
  await expect(event).toContainText("已实现净损益");
  await expect(event).toContainText("逐档成交");
  await event.getByRole("button", { name: "关闭" }).click();
  await details.getByRole("button", { name: "关闭" }).click();
  const orders = await exportCsv(page, "orders");
  expect(orders).toContain("BTCUSDT,futures,LONG,manual,,CLOSED");

  await page.locator(".trade-report").getByRole("link", { name: "交易复盘" }).click();
  await expect(page).toHaveURL(url => url.pathname === "/review" && url.searchParams.get("source") === "manual" &&
    url.searchParams.get("product") === "futures" && !url.searchParams.has("status"));
  await expect(page.getByRole("combobox", { name: "交易产品" })).toHaveValue("futures");
  await expect(page.locator(".review-summary dl")).toContainText("已实现净损益");
  await expect(page.locator(".review-chart canvas").first()).toBeVisible();
  await expect(page.locator(".daily-results tbody tr").first().locator("td").nth(2)).toHaveText("1");
  await checkWidth();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("review.png") });
  const review = await exportCsv(page, "review");
  expect(review).toContain("realized_pnl,cumulative_pnl");
  expect(errors).toEqual([]);
});
