import { expect, test, type Page } from "@playwright/test";
import { completeRegistration } from "./exchangeRegistration";

function searchControls(page: Page, mobile = false) {
  const header = page.locator(".site-header");
  const search = header.getByRole("combobox", { name: "搜索交易对或功能" });
  const selected = header.getByRole("listbox").getByRole("option", { selected: true });
  const open = async () => {
    if (mobile) await header.getByRole("button", { name: "搜索", exact: true }).click();
    else await page.keyboard.press("Control+k");
    await expect(search).toBeFocused();
  };
  return { header, open, search, selected };
}

test("find markets and tools from the keyboard and compact header without submitting orders", async ({ page }, info) => {
  const placements: string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && request.url().includes("/exchange/orders")) placements.push(request.url());
  });
  await page.goto("/markets");
  const { header, open, search, selected } = searchControls(page, info.project.use.isMobile);
  const nav = header.getByRole("navigation", { name: "主要导航" });
  const more = nav.getByRole("button", { name: "更多" });

  await more.click();
  await expect(nav.getByRole("link", { name: "交易复盘" })).toHaveAttribute("href", "/review");
  await expect(nav.getByRole("link", { name: "统一订单" })).toHaveAttribute("href", "/order-center");
  await expect(nav.getByRole("link", { name: "经典工作台" })).toHaveAttribute("href", "/classic/");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(more).toHaveAttribute("aria-expanded", "false");
  await open();
  await search.fill("ＢＴＣ／ＵＳＤＴ");
  await expect(selected).toHaveAttribute("href", "/trade/BTCUSDT");
  await search.press("Enter");
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await nav.getByRole("link", { name: "合约交易" }).click();
  await expect(page).toHaveURL(/\/futures\/BTCUSDT/);
  await open();
  await search.fill("ETH");
  await expect(selected).toHaveAttribute("href", "/futures/ETHUSDT");
  await search.fill("数据中心");
  await expect(selected).toHaveAttribute("href", "/data-center");
  await search.press("Enter");
  // A guest passes through the protected URL before the login redirect.
  await expect(page).toHaveURL(/\/login$/);
  await expect(header.getByRole("listbox")).toHaveCount(0);
  await page.getByRole("link", { name: "去注册" }).click();
  await completeRegistration(page, crypto.randomUUID(), "/data-center");
  await expect(page.getByRole("heading", { name: "数据中心", exact: true })).toBeVisible();
  expect(placements).toEqual([]);
});

// WebKit lets a controlling service worker pass HTTP requests through without
// invoking page.route. Keep the outage fixture deterministic. The install and
// mobile flows exercise the real worker separately.
test.describe("without an instrument feed", () => {
  test.use({ serviceWorkers: "block" });

  test("the pair directory survives a product switch without an executable market snapshot", async ({ page }, info) => {
    // Keep only the initial market directory available. Instrument-specific
    // HTTP snapshots and the live stream are both unavailable during the switch.
    await page.routeWebSocket(url => url.pathname === "/api/v1/exchange/stream", () => {});
    const unavailable = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === "/api/v1/exchange/markets" && url.searchParams.get("symbol") === "BTCUSDT";
    });
    await page.route(url => url.pathname === "/api/v1/exchange/markets" && url.searchParams.has("symbol"),
      route => route.fulfill({ status: 503, json: { detail: "No current snapshot" } }));
    await page.goto("/markets");
    await expect(page).toHaveTitle(/行情 · FD Paper/);
    const { header, open, search, selected } = searchControls(page, info.project.use.isMobile);
    await open();
    await search.fill("BTC");
    await expect(selected).toHaveAttribute("href", "/trade/BTCUSDT");
    await search.press("Enter");
    await expect(page).toHaveTitle(/BTCUSDT · 现货/);
    expect((await unavailable).status()).toBe(503);
    await header.getByRole("link", { name: "合约交易" }).click();
    await expect(page).toHaveTitle(/BTCUSDT · 永续合约/);
    await open();
    await search.fill("ETH");
    await expect(selected).toHaveAttribute("href", "/futures/ETHUSDT");
    await expect(page.locator("#order")).toHaveCount(0);
    await search.press("Enter");
    await expect(page).toHaveURL(/\/futures\/ETHUSDT/);
    await expect(header.getByRole("listbox")).toHaveCount(0);
  });
});
