import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("depth starts a clean reviewed limit, linked to its own order and market", async ({ page }, info) => {
  const requests: { symbol: string; quantity: string; limit_price: string }[] = [];
  const path = "/api/v1/exchange/orders";
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname === path) requests.push(req.postDataJSON());
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  const ticket = page.locator("#order");
  const qty = ticket.getByPlaceholder("0.00", { exact: true });
  const tabs = page.locator(".mobile-trade-tabs");
  const capture = async (name: string) => {
    if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(name + ".png") });
  };
  await expect(ticket.getByRole("button", { name: /^买一/ })).toBeEnabled();
  await capture("terminal");
  await ticket.getByRole("button", { name: "条件单", exact: true }).click();
  await qty.fill("0.002");
  await ticket.getByLabel(/触发价格/).fill("95000");
  if (info.project.use.isMobile) await tabs.getByRole("button", { name: "盘口" }).click();
  const book = page.locator(".order-book");
  await book.getByLabel("盘口聚合精度").selectOption("10");
  await capture("book");
  await book.locator(".bid-levels button").last().click();
  await expect(qty).toHaveValue("");
  await expect(ticket.getByLabel(/触发价格/)).toHaveCount(0);
  const limit = ticket.getByLabel(/委托价格/);
  await expect(limit).toHaveValue(/^\d+\.\d0$/);
  await qty.fill("0.001");
  const preview = ticket.getByRole("button", { name: "预览模拟订单" });
  await preview.click();
  const confirm = page.getByRole("button", { name: "确认模拟下单" });
  await expect(confirm).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(confirm).toHaveCount(0);
  expect(requests).toHaveLength(0);

  // Keep the test order far from a crossing even on a slow machine.
  await limit.fill("20000.00");
  await preview.click();
  const posted = page.waitForResponse(r => r.request().method() === "POST" && new URL(r.url()).pathname === path);
  await confirm.click();
  const receipt = await (await posted).json();
  expect(receipt.event).toBe("HOLD");
  expect(requests).toEqual([expect.objectContaining({ symbol: "BTCUSDT", quantity: "0.001", limit_price: "20000.00" })]);
  expect(requests[0]).not.toHaveProperty("stop_price");
  const activity = page.locator(".activity");
  await expect(activity.getByRole("button", { name: "当前委托 (1)" })).toHaveAttribute("aria-pressed", "true");
  await activity.getByLabel(/仅看当前交易对/).check();
  await expect(activity.getByRole("link", { name: "该交易对订单" })).toHaveAttribute("href", "/orders?symbol=BTCUSDT");
  await expect(activity.getByRole("link", { name: "该交易对复盘" })).toHaveAttribute("href", "/review?symbol=BTCUSDT");
  await activity.getByRole("link", { name: "订单详情" }).click();
  await expect(page).toHaveURL(url => url.pathname === "/orders" && url.searchParams.get("order_id") === receipt.id);
  await expect(page.getByRole("dialog")).toBeVisible();
  expect(requests).toHaveLength(1);
});
