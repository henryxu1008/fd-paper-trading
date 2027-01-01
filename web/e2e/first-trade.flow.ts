import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("first local fill can be checked by ID and reviewed without placing a second order", async ({ page }, info) => {
  const mobile = info.project.use.isMobile;
  await page.setViewportSize(mobile ? { width: 375, height: 812 } : { width: 1366, height: 768 });
  const placements: string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/exchange/orders") {
      placements.push(request.postDataJSON().request_id);
    }
  });
  const fitsScreen = async () => expect(await page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await registerForExchange(page, "/register", crypto.randomUUID());
  const ticket = page.locator("#order");
  const guide = ticket.getByRole("region", { name: "第一笔练习订单" });
  await expect(guide).toContainText("输入数量");
  await fitsScreen();
  const size = ticket.getByRole("textbox", { name: "数量 BTC" });
  const aboveDock = (locator: typeof ticket) => locator.evaluate(el => {
    const dock = document.querySelector(".mobile-dock")?.getBoundingClientRect();
    const bounds = el.getBoundingClientRect();
    return bounds.top >= 0 && bounds.bottom <= (dock?.height ? dock.top : window.innerHeight);
  });
  await expect.poll(() => aboveDock(mobile ? size : ticket.getByRole("button", { name: "练习买入 BTC" }))).toBe(true);
  await ticket.getByRole("button", { name: "市价单", exact: true }).click();
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.001");
  const placed = page.waitForResponse(r => r.request().method() === "POST" &&
    new URL(r.url()).pathname === "/api/v1/exchange/orders");
  await ticket.getByRole("button", { name: "练习买入 BTC", exact: true }).click();
  const response = await placed;
  expect(response.ok()).toBe(true);
  const { id, event } = await response.json();
  expect(event).toBe("BUY");
  await expect(guide.getByRole("link", { name: "查看成交单" })).toBeVisible();

  // Reconstruct the next step from the current account's committed ledger.
  await page.reload();
  await guide.getByRole("link", { name: "查看成交单" }).click();
  await expect(page).toHaveURL(url => url.pathname === "/orders" && url.searchParams.get("order_id") === id);
  const detail = page.getByRole("dialog", { name: "订单详情" });
  await expect(detail).toContainText(id);
  await expect(detail).toContainText("已成交");
  await detail.getByRole("button", { name: "关闭", exact: true }).click();
  if (mobile) {
    const card = page.locator(".order-list tbody tr").first();
    const filters = page.getByRole("button", { name: /筛选条件.*BTCUSDT/ });
    await expect(filters).toHaveAttribute("aria-expanded", "false");
    for (const width of [375, 320]) {
      await page.setViewportSize({ width, height: 812 });
      await fitsScreen();
      await expect.poll(() => aboveDock(card.locator(".order-state"))).toBe(true);
      await expect.poll(() => aboveDock(card.getByRole("button", { name: "详情", exact: true }))).toBe(true);
    }
    await page.setViewportSize({ width: 375, height: 812 });
  }
  await page.locator(".trade-report .wallet-links").getByRole("link", { name: "交易复盘" }).click();
  await expect(page).toHaveURL(url => url.pathname === "/review" && url.searchParams.get("symbol") === "BTCUSDT" &&
    url.searchParams.get("product") === "spot" && url.searchParams.get("source") === "manual");
  await expect(page.locator(".review-summary dl > div").filter({ hasText: "成交笔数" }).locator("dd")).toHaveText("1");
  await fitsScreen();
  expect(placements).toHaveLength(1);
});
