import { expect, test } from "@playwright/test";
import { completeRegistration } from "./exchangeRegistration";

test("find markets and tools from the keyboard and compact header without submitting orders", async ({ page }, info) => {
  const placements: string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && request.url().includes("/exchange/orders")) placements.push(request.url());
  });
  await page.goto("/markets");
  const header = page.locator(".site-header");
  const nav = header.getByRole("navigation", { name: "主要导航" });
  const more = nav.getByRole("button", { name: "更多" });
  const search = header.getByRole("combobox", { name: "搜索交易对或功能" });
  const selected = header.getByRole("listbox").getByRole("option", { selected: true });
  const open = async () => {
    if (info.project.use.isMobile) await header.getByRole("button", { name: "搜索", exact: true }).click();
    else await page.keyboard.press("Control+k");
    await expect(search).toBeFocused();
  };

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
