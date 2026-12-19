import { randomUUID } from "node:crypto";
import { chromium, expect } from "@playwright/test";

const origin = process.env.PAPER_BROWSER_ORIGIN;
if (!origin || !/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin)) throw new Error("Explicit local loopback origin required");
const browser = await chromium.launch({ channel: "msedge", headless: true, args: [
  "--disable-background-networking", "--disable-component-update", "--disable-sync",
] });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const offsite = [];
  const opening = [];
  await page.route("**/*", async (route) => {
    if (new URL(route.request().url()).origin !== origin) {
      offsite.push(route.request().url());
      return route.abort();
    }
    if (route.request().method() === "POST" && route.request().url().endsWith("/paper-perpetual/open")) {
      opening.push(route.request().postDataJSON());
      if (opening.length === 1) {
        const committed = await route.fetch({ maxRedirects: 0, maxRetries: 0 });
        expect(committed.ok()).toBe(true);
        return route.abort("connectionreset");
      }
    }
    await route.continue();
  });

  await page.goto(origin);
  await expect(page).toHaveURL(/\/login$/);
  await page.getByRole("link", { name: "Register" }).click();
  await page.locator('input[type="email"]').fill("perpetual-" + randomUUID() + "@example.invalid");
  await page.locator('input[type="password"]').fill("browser-local-fake-123");
  await page.getByRole("button", { name: "Register" }).click();
  await expect(page).toHaveURL(/\/$/);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByRole("link", { name: "交易终端", exact: true }).click();

  await expect(page.getByRole("heading", { name: "BTC-USD", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "模拟永续", exact: true }).click();
  await expect(page.getByRole("heading", { name: "BTC/USDT" })).toBeVisible();
  const wallet = page.locator('dl[aria-label="模拟 USDT 钱包"]').getByRole("definition");
  const receipt = page.getByRole("listitem").filter({ hasText: "开仓 · 多仓" });
  await expect(wallet.filter({ hasText: /^10000(?:\.0+)? USDT$/ })).toHaveCount(2);
  await page.getByLabel("数量（BTC）").fill("0.02");
  await page.getByLabel("逐仓杠杆").selectOption("10");
  await page.getByRole("button", { name: "开多仓" }).click();
  await expect(page.getByRole("alert")).toContainText("未能确认操作结果");
  await expect(receipt).toHaveCount(1);
  await page.reload();
  await expect(page.getByRole("button", { name: "按原编号恢复" })).toBeVisible();
  expect(opening).toHaveLength(1);
  await page.getByRole("button", { name: "按原编号恢复" }).click();
  await expect(page.getByRole("button", { name: "平仓", exact: true })).toBeEnabled();
  expect(opening).toHaveLength(2);
  expect(opening[1]).toEqual(opening[0]);
  await expect(receipt).toHaveCount(1);
  await expect(wallet.filter({ hasText: /^100(?:\.0+)? USDT$/ })).toHaveCount(1);
  await page.getByRole("button", { name: "平仓", exact: true }).click();
  await expect(page.getByText("平仓 · 多仓")).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(origin + "/m?market=perpetual");
  await expect(page.getByRole("heading", { name: "BTC/USDT" })).toBeVisible();
  await page.getByRole("radio", { name: "做空" }).check();
  await page.getByLabel("数量（BTC）").fill("0.02");
  await page.getByLabel("逐仓杠杆").selectOption("10");
  await page.getByRole("button", { name: "开空仓" }).click();
  await expect(page.getByText("开仓 · 空仓")).toBeVisible();
  await page.getByRole("button", { name: "上涨", exact: true }).click();
  await expect(page.getByText("模拟强平 · 空仓")).toBeVisible();
  await expect(page.getByText("强平结算", { exact: true })).toBeVisible();
  await expect(page.getByText("当前账户没有模拟永续持仓。")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.reload();
  await expect(page.getByText("模拟强平 · 空仓")).toBeVisible();
  expect(opening).toHaveLength(3);
  await page.getByRole("button", { name: "模拟现货" }).click();
  await expect(page.getByRole("region", { name: "模拟现货交易终端" })).toBeVisible();
  expect(offsite).toEqual([]);
  console.log("PASS: Edge 1440px open long, lost ACK, reload/manual same-key recovery, normal close; 390px open short, synthetic upward mark/liquidation, receipt/journal persisted on reload, spot switch, zero offsite");
} finally {
  await browser.close();
}
