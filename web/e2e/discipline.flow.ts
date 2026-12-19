import { expect, test } from "@playwright/test";

test("enforce a daily limit in the ticket, allow selling, and keep an active break after reload", async ({ page }, info) => {
  const password = crypto.randomUUID();
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("limits-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator("#order .place")).toBeVisible();
  await page.goto("/account");
  await page.locator(".profile-links").getByRole("link", { name: "交易纪律" }).click();
  const panel = page.locator(".discipline-page");
  const dialog = page.getByRole("dialog");
  const save = async (name: string) => {
    await dialog.getByLabel("当前密码").fill(password);
    await dialog.getByRole("button", { name, exact: true }).click();
    await expect(dialog).toHaveCount(0);
  };
  await panel.getByRole("button", { name: "调整限额" }).click();
  await dialog.getByLabel("每日新增风险指令上限").fill("1");
  await dialog.getByLabel("每日净亏损上限").fill("250");
  await save("保存限额");
  await expect(panel.getByText("已修改交易限额")).toBeVisible();

  await page.goto("/trade/BTCUSDT#order");
  const ticket = page.locator("#order");
  const qty = ticket.getByPlaceholder("0.00", { exact: true });
  await qty.fill("0.002");
  const buy = ticket.getByRole("button", { name: "模拟买入 BTC" });
  await buy.click();
  await expect(ticket.getByText("今日新增风险指令已达上限。")).toBeVisible();
  await expect(buy).toBeDisabled();
  // Changing side replaces the form. A fast fill on the outgoing buy form
  // would be discarded. Wait for the fresh ticket AND the wallet after the buy.
  const side = ticket.getByRole("button", { name: "卖出", exact: true });
  await side.click();
  await expect(side).toHaveAttribute("aria-pressed", "true");
  await expect(ticket.getByRole("link", { name: "0.002 BTC", exact: true })).toBeVisible();
  const sell = ticket.getByRole("button", { name: "模拟卖出 BTC" });
  await expect(sell).toBeEnabled();
  await qty.fill("0.001");
  await expect(qty).toHaveValue("0.001");
  const sold = page.waitForResponse(r => r.url().endsWith("/exchange/orders") && r.request().method() === "POST");
  await sell.click();
  expect((await sold).ok()).toBe(true);
  await expect(ticket.getByRole("link", { name: "0.001 BTC", exact: true })).toBeVisible();
  await ticket.getByRole("button", { name: "买入", exact: true }).click();
  await ticket.getByRole("link", { name: /交易纪律/ }).click();
  await expect(panel.getByRole("progressbar", { name: "今日新增风险指令" })).toHaveAttribute("value", "1");
  const start = panel.getByRole("button", { name: "开启冷静期" });
  await start.click();
  await dialog.getByLabel("持续时间").selectOption("60");
  await save("确认开启");
  await page.reload();
  await expect(start).toBeDisabled();
  await expect(panel.getByText("冷静期内暂停新增风险。")).toBeVisible();
  await expect(panel.getByText("今日新增风险指令已达上限。")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("discipline.png"), fullPage: true });

  await panel.getByRole("button", { name: "调整限额" }).click();
  await dialog.getByLabel("每日新增风险指令上限").clear();
  await dialog.getByLabel("每日净亏损上限").clear();
  await save("保存限额");
  await expect(panel.getByText("今日新增风险指令已达上限。")).toHaveCount(0);
  await expect(start).toBeDisabled();
  await page.goto("/futures/BTCUSDT#order");
  await expect(ticket.getByText("冷静期内暂停新增风险。")).toBeVisible();
  await expect(ticket.getByRole("button", { name: "模拟开多 BTC" })).toBeDisabled();
});
