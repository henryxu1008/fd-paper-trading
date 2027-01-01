import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("restore only layout and review a chart or keyboard draft before a paper order", async ({ page }, info) => {
  const mobile = !!info.project.use.isMobile;
  const orders: string[] = [];
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname.endsWith("/exchange/orders")) orders.push(req.url());
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  const ticket = page.locator("#order");
  const quantity = ticket.getByPlaceholder("0.00", { exact: true });
  const chart = async () => {
    await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
    if (mobile) await page.locator(".mobile-trade-tabs").getByText("图表").click();
  };
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  await chart();
  await button("双图联动").click();
  await button("工作区").click();
  await dialog.getByLabel("工作区名称").fill("Session");
  await button("保存工作区").click();
  await expect(button("恢复工作区 Session")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await dialog.getByRole("button", { name: "关闭", exact: true }).click();
  await button("单图").click();

  await page.goto("/trade/ETHUSDT?tf=1h&side=sell");
  await quantity.fill("0.002");
  await chart();
  await button("工作区").click();
  await button("恢复工作区 Session").click();
  await expect(page).toHaveURL(url => url.pathname === "/trade/BTCUSDT" && url.searchParams.has("tf")
    && !url.searchParams.has("side") && !url.hash);
  await chart();
  await expect(button("双图联动")).toHaveAttribute("aria-pressed", "true");
  await expect(quantity).toHaveValue("");
  await button("图上触发价").click();
  const target = page.locator(".primary-plot .main-pane .chart-target").first();
  const position = { x: 85, y: 82 };
  if (mobile) await target.tap({ position });
  else await target.click({ position });
  await expect(ticket.getByLabel(/触发价格/)).toHaveValue(/^\d+\.\d{2}$/);
  await expect(ticket.getByRole("button", { name: "预览订单" })).toBeVisible();
  expect(orders).toEqual([]);

  // Discard the chart price and size even if the selected product has
  // cached candles for the target interval.
  await quantity.fill("0.003");
  await chart();
  const boll = page.getByRole("button", { name: /BOLL/ });
  await boll.click();
  await button("分时").click();
  await button("图上下单").click();
  await button("全屏").click();
  const interval = page.locator(".chart-tools").getByRole("button", { name: "5m", exact: true });
  await interval.click();
  await expect(interval).toHaveAttribute("aria-pressed", "true");
  await expect(button("图上下单")).toHaveAttribute("aria-pressed", "false");
  await expect(boll).toHaveAttribute("aria-pressed", "true");
  await expect(button("分时")).toHaveAttribute("aria-pressed", "true");
  await button("退出全屏").click();
  if (mobile) await page.locator(".mobile-trade-tabs").getByText("交易", { exact: true }).click();
  await expect(ticket.getByLabel(/触发价格/)).toHaveCount(0);
  await expect(quantity).toHaveValue("");
  await expect(ticket.getByRole("button", { name: "买入 BTC" })).toBeVisible();
  expect(orders).toEqual([]);

  if (!mobile) {
    await ticket.getByRole("button", { name: "市价单" }).click();
    await quantity.fill("0.001");
    await quantity.blur();
    await page.keyboard.press("Shift+b");
    await expect(ticket.getByLabel(/委托价格/)).toHaveValue(/^\d+(\.\d+)?$/);
    await page.keyboard.press("Shift+p");
    await expect(dialog).toContainText("BTCUSDT");
    expect(orders).toEqual([]);
    await button("确认下单").click();
    await expect.poll(() => orders.length).toBe(1);
  }
});
