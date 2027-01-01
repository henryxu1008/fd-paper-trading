import { test, expect } from "@playwright/test";

test("a saved watchlist, linked markets, keyboard shortcuts and custom columns", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", e => errors.push(e));
  const mobile = !!info.project.use.isMobile;
  const chart = async () => {
    if (mobile) await page.locator(".mobile-trade-tabs").getByText("图表").click();
  };
  const width = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);
  await page.goto("/markets?cat=favorites");
  await page.getByRole("button", { name: "新建分组" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("分组名称").fill("Core");
  await dialog.getByLabel("BTC/USDT", { exact: true }).check();
  await dialog.getByLabel("ETH/USDT", { exact: true }).check();
  await dialog.getByRole("button", { name: "保存分组" }).click();
  await expect(page.getByLabel("自选分组")).toHaveValue("Core");
  await page.goto("/trade/BTCUSDT");
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
  if (mobile) await page.locator(".mobile-trade-tabs").getByText("市场").click();
  const rail = page.locator(".market-rail");
  await rail.locator(".favorite-tab").click();
  await rail.getByLabel("自选分组").selectOption("Core");
  await expect(rail.locator(".pair-list a")).toHaveCount(2);
  await width();
  if (!mobile) {
    const divider = page.locator(".market-divider");
    const start = (await divider.boundingBox())!;
    await page.mouse.move(start.x + 6, start.y + 60);
    await page.mouse.down();
    await page.mouse.move(start.x + 36, start.y + 60, { steps: 5 });
    await page.mouse.up();
    await expect.poll(async () => (await rail.boundingBox())!.width).toBeGreaterThan(330);
    await page.reload();
    await expect.poll(async () => (await rail.boundingBox())?.width ?? 0).toBeGreaterThan(330);
    await page.keyboard.press("Shift+h");
    await expect(dialog).toContainText("Shift + K");
    await page.keyboard.press("Escape");
    await expect(page.locator(".terminal-tools dialog")).toHaveCount(0);
    await page.keyboard.press("Shift+k");
  } else {
    await chart();
    await page.getByRole("button", { name: "双图联动" }).click();
  }
  await expect(page.locator(".compare-chart .main-pane canvas").first()).toBeVisible();
  await page.getByRole("button", { name: "四图联动" }).click();
  const peer = page.getByLabel("对比交易对 1");
  await peer.selectOption("XAUUSD");
  const five = page.locator(".chart-tools").getByRole("button", { name: "5m", exact: true });
  const mainCandles = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname.endsWith("/exchange/markets") &&
      url.searchParams.get("timeframe") === "5m" && url.searchParams.get("symbol") === "BTCUSDT";
  });
  await five.click();
  await expect(page).toHaveURL(/tf=5m/);
  await (await mainCandles).finished();
  await expect(five).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".compare-chart .main-pane")).toHaveCount(3);
  await page.reload();
  await chart();
  await expect(page.getByLabel("对比交易对 1")).toHaveValue("XAUUSD");
  await expect(five).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".compare-chart .main-pane")).toHaveCount(3);
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("desk.png") });
  if (!mobile) {
    await page.getByRole("button", { name: "自定义布局" }).click();
    await dialog.getByRole("button", { name: "恢复默认布局" }).click();
    await expect(rail).toBeVisible();
    await expect(page.locator(".compare-chart")).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});
