import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("guide, limit, replace, cancel and follow the linked orders", async ({ page }, info) => {
  const mobile = info.project.use.isMobile;
  const path = "/api/v1/exchange/orders";
  const posts: string[] = [];
  page.on("request", request => {
    const url = new URL(request.url()).pathname;
    if (request.method() === "POST" && url.startsWith(path)) posts.push(url);
  });
  const posted = (endpoint: string) => page.waitForResponse(response =>
    response.request().method() === "POST" && new URL(response.url()).pathname === endpoint);
  const capture = async (name: string) => {
    if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(name + ".png") });
  };
  const fits = async () => expect(await page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth &&
    Array.from(document.querySelectorAll("dialog[open]")).every(d => d.scrollWidth <= d.clientWidth))).toBe(true);
  await registerForExchange(page, "/register", crypto.randomUUID());
  const nav = page.getByRole("navigation", { name: "交易快捷操作" });
  await expect(nav).toBeVisible();
  await expect(page).toHaveTitle(/BTCUSDT · 现货 · FD Paper/);
  await fits();
  await capture("workspace");
  if (mobile) await nav.getByRole("button", { name: "练习指南" }).click();
  else await page.keyboard.press("Shift+i");
  const guide = page.getByRole("dialog", { name: "现货练习指南" });
  await expect(guide).toBeVisible();
  await capture("guide");
  await guide.getByRole("button", { name: "定位下单面板" }).click();
  const ticket = page.locator("#order");
  await expect(ticket).toBeFocused();
  await ticket.getByRole("button", { name: "限价单", exact: true }).click();
  await ticket.getByLabel(/委托价格/).fill("20000.00");
  const quantity = ticket.getByRole("textbox", { name: "数量 BTC" });
  await quantity.fill("0.001");
  await page.keyboard.press("Shift+j");
  await expect(quantity).toBeFocused();
  await quantity.fill("0.001");
  const placement = posted(path);
  await ticket.getByRole("button", { name: "练习买入 BTC", exact: true }).click();
  const original = await (await placement).json();
  expect(original.event).toBe("HOLD");
  const jump = nav.getByRole("button", { name: /当前挂单.*1/ });
  await expect(jump).toBeEnabled();
  if (mobile) await jump.click();
  else await page.keyboard.press("Shift+j");
  const activity = page.locator(".activity");
  await expect(activity.getByRole("button", { name: /当前委托/ })).toBeFocused();
  await expect(activity.getByLabel(/仅看当前交易对/)).toBeChecked();
  await capture("activity");
  await activity.getByRole("button", { name: "改单", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "修改限价单" });
  await expect(dialog).toContainText(original.id);
  await expect(dialog.getByRole("button", { name: "预览改单" })).toBeDisabled();
  await dialog.getByLabel(/新限价/).fill("22000");
  await dialog.getByLabel(/新剩余量/).fill("0.002");
  for (const label of [/新限价/, /新剩余量/]) {
    const field = dialog.getByLabel(label);
    await expect(field).toBeVisible();
    expect(await field.evaluate(el => el.clientWidth)).toBeGreaterThan(70);
  }
  await capture("editor");
  await dialog.getByRole("button", { name: "预览改单" }).click();
  await expect(dialog.getByRole("heading", { name: "核对改单" })).toBeFocused();
  for (const value of ["44", "20.02", "0.044", "44.044", "24.024"]) {
    await expect(dialog.getByText(value + " USDT", { exact: true })).toBeVisible();
  }
  await fits();
  await capture("preview");
  expect(posts).toEqual([path]);
  const replacePath = path + "/" + original.id + "/replace";
  const replaced = posted(replacePath);
  await dialog.getByRole("button", { name: "确认修改委托" }).click();
  const receipt = await replaced;
  expect(receipt.ok()).toBe(true);
  const payload = receipt.request().postDataJSON();
  expect(payload.request_id).not.toBe(original.id);
  expect(payload).toMatchObject({ quantity: "0.002", limit_price: "22000" });
  expect(Number(payload.expected_quantity)).toBe(0.001);
  expect(Number(payload.expected_limit_price)).toBe(20000);
  const next = await receipt.json();
  expect(next.id).not.toBe(original.id);
  expect(next.execution.replaces_order_id).toBe(original.id);
  await expect(dialog).toHaveCount(0);
  await expect(activity).toContainText(/22,?000/);
  const cancelPath = path + "/" + next.id + "/cancel";
  const cancelled = posted(cancelPath);
  await activity.getByRole("button", { name: "撤单", exact: true }).click();
  expect((await cancelled).ok()).toBe(true);
  await expect(activity).toContainText("没有未成交委托");
  // The compact activity panel owns the filtered links while the ticket is hidden.
  const history = (mobile ? activity : nav).getByRole("link", { name: "委托记录" });
  await expect(history).toBeVisible();
  await history.click();
  await expect(page).toHaveURL(url => url.pathname === "/orders" && url.searchParams.get("symbol") === "BTCUSDT" &&
    url.searchParams.get("product") === "spot" && url.searchParams.get("source") === "manual");
  await page.goto("/orders?order_id=" + original.id);
  const detail = page.getByRole("dialog", { name: "订单详情" });
  await expect(detail).toContainText(original.id);
  await detail.getByRole("link", { name: "查看新单" }).click();
  await expect(detail).toContainText(next.id);
  await expect(detail.getByRole("link", { name: "查看原单" })).toHaveAttribute("href", "/orders?order_id=" + original.id);
  await expect(detail.getByRole("button", { name: "改单", exact: true })).toHaveCount(0);
  await fits();
  expect(posts).toEqual([path, replacePath, cancelPath]);
});

test("a narrow contract or option ticket keeps its terms and activity filters visible", async ({ page }, info) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await registerForExchange(page, "/register", crypto.randomUUID());
  for (const product of ["futures", "options"]) {
    await page.goto("/" + product + "/BTCUSDT");
    const panel = page.locator("#order");
    await expect(panel.locator("fieldset")).toBeVisible();
    for (const locale of ["en", "ja", "zh"]) {
      await page.getByLabel("Language", { exact: true }).selectOption(locale);
      await expect(page.locator("html")).toHaveAttribute("lang", locale === "zh" ? "zh-CN" : locale);
      await expect.poll(() => panel.evaluate(el => el.scrollWidth <= el.clientWidth &&
        Array.from(el.querySelectorAll("fieldset, .option-tabs, .input-row, .form-row")).every(row =>
          row.scrollWidth <= row.clientWidth + 1))).toBe(true);
    }
    if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(product + "-320.png") });
    await page.getByRole("navigation", { name: "交易视图" }).getByRole("button", {
      name: product === "options" ? "订单" : "持仓",
    }).click();
    const activity = page.locator(".activity");
    const link = activity.getByRole("link", { name: product === "options" ? "已结算订单" : "委托记录" });
    const suffix = product === "options" ? "&status=EXPIRED" : "";
    await expect(link).toHaveAttribute("href", "/orders?symbol=BTCUSDT&product=" + product + "&source=manual" + suffix);
    await activity.getByLabel(/仅看当前交易对/).uncheck();
    await expect(link).toHaveAttribute("href", "/orders?product=" + product + "&source=manual" + suffix);
  }
});

test("read field errors, review the fill day, and keep shortcuts usable across languages", async ({ page }, info) => {
  if (info.project.use.isMobile) await page.setViewportSize({ width: 320, height: 740 });
  await registerForExchange(page, "/register", crypto.randomUUID());
  const quantity = page.getByRole("textbox", { name: "数量 BTC" });
  const trade = page.getByRole("button", { name: "练习买入 BTC", exact: true });
  await expect(trade).toBeEnabled();
  const language = page.getByLabel("Language", { exact: true });
  for (const locale of ["ja", "zh-TW", "en", "zh"]) {
    await language.selectOption(locale);
    await expect(page.locator("html")).toHaveAttribute("lang", locale === "zh" ? "zh-CN" : locale);
    const nav = page.locator(".trade-journey");
    await expect.poll(() => page.locator("#order fieldset").first().evaluate(el =>
      el.scrollWidth <= el.clientWidth && Array.from(el.children).every(item =>
        item.getBoundingClientRect().right <= el.getBoundingClientRect().right + 1))).toBe(true);
    await expect(nav).toBeVisible();
    expect(await nav.evaluate(el => el.scrollWidth <= el.clientWidth &&
      Array.from(el.children).every(item => item.scrollWidth <= item.clientWidth))).toBe(true);
  }
  await quantity.fill("0");
  await trade.click();
  await expect(quantity).toHaveAttribute("aria-invalid", "true");
  await expect(quantity).toHaveAccessibleDescription(/请输入正数/);
  await quantity.fill("0.001");
  await expect(quantity).toHaveAttribute("aria-invalid", "false");
  await trade.click();
  await page.getByRole("link", { name: "查看成交单" }).click();
  const dialog = page.getByRole("dialog", { name: "订单详情" });
  await dialog.getByRole("link", { name: "复盘最近成交日" }).click();
  await expect(page).toHaveURL(url => url.pathname === "/review" && !!url.searchParams.get("start") &&
    url.searchParams.get("start") === url.searchParams.get("end") && url.searchParams.get("symbol") === "BTCUSDT" &&
    url.searchParams.get("source") === "manual" && url.searchParams.get("product") === "spot");
  await expect(page.locator(".review-summary dl > div").filter({ hasText: "成交笔数" }).locator("dd")).toHaveText("1");
});
