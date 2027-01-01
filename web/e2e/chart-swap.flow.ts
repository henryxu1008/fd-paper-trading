import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("compare the same candle and swap markets without carrying over a draft", async ({ page }, info) => {
  const mobile = !!info.project.use.isMobile;
  const errors: Error[] = [], orders: string[] = [];
  page.on("pageerror", err => errors.push(err));
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname.endsWith("/exchange/orders")) orders.push(req.url());
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/trade/BTCUSDT?tf=5m&side=buy");
  const quantity = page.locator("#order").getByPlaceholder("0.00", { exact: true });
  const showChart = async () => {
    await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
    if (mobile) await page.locator(".mobile-trade-tabs").getByText("图表").click();
    await expect(page.locator(".chart-tools").getByRole("button", { name: "5m", exact: true }))
      .toHaveAttribute("aria-pressed", "true");
  };
  await quantity.fill("0.002");
  await showChart();
  await page.getByRole("button", { name: "双图联动" }).click();
  const peer = page.getByLabel("对比交易对 1");
  const panel = page.locator(".compare-chart");
  const promote = (symbol: string) => panel.getByRole("link", { name: "打开交易对 " + symbol + " · 设为主图" });
  await peer.selectOption("ETHUSDT");
  await expect(promote("ETHUSDT")).toHaveAttribute("href", "/trade/ETHUSDT?tf=5m");
  await expect(panel.locator(".main-pane canvas").first()).toBeVisible();
  const lines = page.getByRole("button", { name: "委托与持仓线" });
  await expect(lines).toHaveAttribute("aria-pressed", "true");
  await lines.click();
  await expect(lines).toHaveAttribute("aria-pressed", "false");
  await expect(quantity).toHaveValue("0.002");
  if (!mobile) {
    const primary = page.locator(".primary-plot");
    await primary.locator(".main-pane .chart-target").hover({ position: { x: 175, y: 100 } });
    await expect(primary.locator(".ohlc")).toContainText("UTC");
    const stamp = (await primary.locator(".ohlc").innerText()).split("UTC")[0].trim();
    await expect(panel.locator(".ohlc")).toContainText(stamp + " UTC");
    await promote("ETHUSDT").press("Enter");
  } else await promote("ETHUSDT").tap();
  await expect(page).toHaveURL(url => url.pathname === "/trade/ETHUSDT" && url.search === "?tf=5m" && !url.hash);
  await expect(quantity).toHaveValue("");
  await showChart();
  await expect(peer).toHaveValue("BTCUSDT");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await promote("BTCUSDT").click();
  await expect(page).toHaveURL(url => url.pathname === "/trade/BTCUSDT" && url.search === "?tf=5m" && !url.hash);
  await expect(quantity).toHaveValue("");
  await showChart();
  await expect(peer).toHaveValue("ETHUSDT");
  expect(errors).toEqual([]);
  expect(orders).toEqual([]);
});
