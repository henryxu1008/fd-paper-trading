import { randomUUID } from "node:crypto";
import { chromium, expect } from "@playwright/test";

const origin = process.env.PAPER_BROWSER_ORIGIN ?? "http://127.0.0.1:38581";
if (!/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(origin)) throw new Error("Local loopback only");
const browser = await chromium.launch({ channel: "msedge", headless: true, args: [
  "--disable-background-networking", "--disable-component-update", "--disable-sync",
] });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const offsite = [];
  await page.route("**/*", async (route) => {
    if (new URL(route.request().url()).origin !== origin) {
      offsite.push(route.request().url());
      await route.abort();
    } else {
      await route.continue();
    }
  });
  await page.goto(origin);
  await expect(page).toHaveURL(/\/login$/);
  await page.getByRole("link", { name: "Register" }).click();
  const email = "browser-" + randomUUID() + "@example.invalid";
  await page.locator('input[type="email"]').fill(email);
  await page.locator('input[type="password"]').fill("browser-local-fake-123");
  await page.getByRole("button", { name: "Register" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText("模拟行情 · 虚拟资金")).toBeVisible();
  await expect(page.getByRole("link", { name: "Strategies" })).toHaveCount(0);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("combobox").first()).toBeVisible();

  await page.getByRole("link", { name: "交易终端", exact: true }).click();
  await expect(page.getByRole("heading", { name: "BTC-USD", exact: true })).toBeVisible();
  await expect(page.getByText("暂无盘口深度来源，不展示挂单档位或数量。")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1440);
  await expect(page.getByText(/Available cash: (?!0\.00)/)).toBeVisible();
  await page.getByLabel("Quantity").fill("0.02");
  await page.getByRole("button", { name: "BUY BTC-USD", exact: true }).click();
  await expect(page.getByText("Order submitted")).toBeVisible();

  await page.getByLabel("Type").selectOption("LIMIT");
  await page.getByLabel("Quantity").fill("0.01");
  await page.getByLabel("Limit price").fill("45000");
  await page.getByRole("button", { name: "BUY BTC-USD", exact: true }).click();
  await expect(page.getByText("Order submitted")).toBeVisible();

  await page.getByRole("link", { name: "Orders", exact: true }).click();
  const cancel = page.getByRole("button", { name: "Cancel", exact: true });
  await expect(cancel).toBeVisible();
  page.once("dialog", (dialog) => dialog.accept());
  await cancel.click();
  await expect(page.getByRole("cell", { name: "CANCELLED", exact: true })).toBeVisible();
  await page.getByLabel("Status").selectOption("Open");
  await expect(page.getByText(/No orders for this account/)).toBeVisible();

  await page.getByRole("button", { name: "Log out", exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page).toHaveURL(/\/login$/);
  await page.locator('input[type="email"]').fill(email);
  await page.locator('input[type="password"]').fill("browser-local-fake-123");
  await page.locator('button[type="submit"]').click();
  await expect(page).toHaveURL(/\/$/);
  await page.goto(origin + "/m");
  await expect(page.getByText("模拟交易")).toBeVisible();
  await expect(page.getByRole("button", { name: /Strat/ })).toHaveCount(0);
  await page.getByRole("button", { name: /Pos/ }).click();
  // In the mobile positions page, the held symbol appears only from the ledger.
  await expect(page.getByText("BTC-USD", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: /Watch/ }).click();
  await page.getByText("BTC-USD", { exact: true }).click();
  await expect(page.getByRole("region", { name: "模拟现货交易终端" })).toBeVisible();
  const mobileOverflow = await page.evaluate(() => [...document.querySelectorAll("body *")].filter(el => el.getBoundingClientRect().right > innerWidth + 1).map(el => [el.tagName, typeof el.className === "string" ? el.className : "", Math.round(el.getBoundingClientRect().right)]).slice(0,12));
  expect(mobileOverflow).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByLabel("Side").selectOption("SELL");
  await page.getByLabel("Quantity").fill("0.02");
  await page.getByRole("button", { name: "SELL BTC-USD", exact: true }).click();
  await expect(page.getByText("Order submitted")).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: /Pos/ }).click();
  await expect(page.getByText(/No open positions/i)).toBeVisible();
  expect(offsite).toEqual([]);
  console.log("PASS: Edge desktop register/account/market buy/limit/cancel, 390px spot sell and persisted zero position after reload, no offsite requests");
} finally {
  await browser.close();
}
