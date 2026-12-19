import { randomUUID } from "node:crypto";
import { chromium, expect } from "@playwright/test";

const origin = process.env.PAPER_BROWSER_ORIGIN;
if (!origin || !/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin)) throw new Error("Explicit local loopback origin required");
const browser = await chromium.launch({ channel: "msedge", headless: true, args: [
  "--disable-background-networking", "--disable-component-update", "--disable-sync",
] });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const offsite = [];
  const commerce = [];
  const guardLoopback = async (route) => {
    if (new URL(route.request().url()).origin !== origin) {
      offsite.push(route.request().url());
      return route.abort();
    }
    if (/\/paper-(markets|perpetual)\b/.test(new URL(route.request().url()).pathname) &&
      route.request().method() !== "GET") commerce.push(route.request().url());
    await route.continue();
  };
  await page.route("**/*", guardLoopback);
  await page.clock.install();
  await page.goto(origin);
  await expect(page).toHaveURL(/\/login$/);
  await page.getByRole("link", { name: "Register" }).click();
  const email = "markets-" + randomUUID() + "@example.invalid";
  await page.locator('input[type="email"]').fill(email);
  await page.locator('input[type="password"]').fill("market-test-123");
  await page.getByRole("button", { name: "Register" }).click();
  await expect(page).toHaveURL(/\/$/);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByRole("link", { name: "行情中心" }).click();
  await expect(page.getByText("本机合成行情 · 非实时市场")).toBeVisible();
  await expect(page.getByRole("img", { name: "BTC/USDT 1 小时 合成 K 线" })).toBeVisible();
  await expect(page.getByLabel("当前模拟报价").getByRole("definition").first()).not.toHaveText("—");
  await expect(page.getByRole("link", { name: "进入 BTC 模拟永续" })).toBeVisible();

  // A second tab changes only the synthetic quote. The observer never clicks Update.
  await expect(page.getByText(/最近一根：.*收 50000(?:\.0+)?$/)).toBeVisible();
  const writer = await page.context().newPage();
  await writer.route("**/*", guardLoopback);
  await writer.goto(origin + "/login");
  await writer.locator('input[type="email"]').fill(email);
  await writer.locator('input[type="password"]').fill("market-test-123");
  await writer.locator('button[type="submit"]').click();
  await expect(writer).toHaveURL(/\/$/);
  await writer.goto(origin + "/instruments/BTC-USD?market=perpetual");
  await writer.getByRole("button", { name: "下跌", exact: true }).click();
  await expect(writer.locator(".pp-mark")).toHaveText(/^38000(?:\.0+)? USDT$/);
  await writer.close();
  await page.bringToFront();
  await page.clock.fastForward(31000);
  await expect(page.getByLabel("当前模拟报价").getByRole("definition").first()).toHaveText(/^38000(?:\.0+)? USDT$/);
  await expect(page.getByText(/最近一根：.*收 38000(?:\.0+)?$/)).toBeVisible();
  expect(commerce).toHaveLength(1);

  await page.getByRole("searchbox", { name: "搜索交易对" }).fill("黄金");
  await expect(page.getByRole("button", { name: "自选 BTC/USDT", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: /^XAU\/USD 黄金/ }).click();
  await expect(page.getByText("黄金仅供查看，不支持模拟下单。")).toBeVisible();
  await expect(page.getByRole("link", { name: "进入 BTC 模拟永续" })).toHaveCount(0);
  await expect(page.getByRole("img", { name: "XAU/USD 1 小时 合成 K 线" })).toBeVisible();
  const dayRequest = page.waitForRequest(req => new URL(req.url()).pathname.endsWith("/paper-markets/XAU-USD/bars") && new URL(req.url()).searchParams.get("timeframe") === "1d");
  await page.getByRole("button", { name: "日线" }).click();
  await dayRequest;
  await expect(page.getByRole("img", { name: "XAU/USD 日线 合成 K 线" })).toBeVisible();
  await page.getByRole("button", { name: "自选 XAU/USD", exact: true }).click();
  await expect(page.getByRole("button", { name: "自选 XAU/USD", exact: true })).toHaveAttribute("aria-pressed", "true");

  await page.goto(origin + "/instruments/XAU-USD");
  await expect(page).toHaveURL(/\/markets\?symbol=XAU-USD$/);
  await expect(page.getByText("黄金仅供查看，不支持模拟下单。")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(origin + "/m?view=markets");
  await page.getByRole("button", { name: "我的自选" }).click();
  await expect(page.getByRole("button", { name: "自选 XAU/USD", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "自选 BTC/USDT", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: /^XAU\/USD 黄金/ }).click();
  await expect(page.getByRole("img", { name: "XAU/USD 1 小时 合成 K 线" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByRole("button", { name: "全部", exact: true }).click();
  await page.getByRole("button", { name: /^BTC\/USDT 比特币/ }).click();
  await page.getByRole("button", { name: "进入 BTC 模拟永续" }).click();
  await expect(page.getByRole("heading", { name: "永续交易单" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "模拟市场" })).toBeVisible();
  expect(commerce).toHaveLength(1);
  await page.getByRole("button", { name: "上涨", exact: true }).click();
  const perpetualMark = page.locator(".pp-mark");
  await expect(perpetualMark).toHaveText(/^62000(?:\.0+)? USDT$/);
  await page.getByRole("button", { name: "行情", exact: true }).click();
  await expect(page.getByLabel("当前模拟报价").getByRole("definition").first()).toHaveText(/^62000(?:\.0+)? USDT$/);
  expect(commerce).toHaveLength(2);
  expect(commerce.every(path => /\/paper-perpetual\/scenario$/.test(path))).toBe(true);
  expect(offsite).toEqual([]);
  console.log("PASS: Edge 1440px BTC/XAU server quotes and automatic cross-tab OHLC refresh, search, two chart intervals, gold read-only; 390px persisted watchlist, no overflow, actual BTC perpetual entry sharing the server price, no order/market POST or offsite request.");
} finally {
  await browser.close();
}
