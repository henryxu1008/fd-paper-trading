import { expect, test } from "@playwright/test";

test("spot execution policies, timed releases and cancelling the parent order", async ({ page }, info) => {
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("advanced-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));

  const ticket = page.locator("#order");
  const activity = page.locator(".activity");
  const buy = ticket.getByRole("button", { name: "模拟买入 BTC" });
  const mode = ticket.getByRole("combobox", { name: "执行方式" });
  const size = ticket.getByPlaceholder("0.00", { exact: true });
  const cancel = activity.getByRole("button", { name: "撤单" });
  const checkWidth = async () =>
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);

  await expect(mode).toHaveValue("IOC");
  await mode.selectOption("FOK");
  await size.fill("0.0001");
  await buy.click();
  await expect(activity.locator("tbody")).toContainText("0.0001");
  await ticket.getByRole("button", { name: "限价单" }).click();
  await ticket.getByLabel(/委托价格/).fill("10000");
  await size.fill("0.01");
  await mode.selectOption("post_only");
  await ticket.getByRole("checkbox", { name: "模拟盘口排队" }).check();
  await buy.click();
  await expect(activity.locator("tbody")).toContainText("Post Only");
  await expect(activity.locator("tbody")).toContainText("前方排队量");
  const history = activity.getByRole("link", { name: "查看最近成交" });
  await expect(history).toHaveCount(0);
  await cancel.click();
  await expect(cancel).toHaveCount(0);
  await expect(history).toHaveAttribute("href", "/orders?symbol=BTCUSDT");
  await mode.selectOption("iceberg");
  await expect(ticket.getByRole("checkbox", { name: "模拟盘口排队" })).toHaveCount(0);
  await ticket.getByLabel(/每笔展示量/).fill("0.002");
  await size.fill("0.01");
  await buy.click();
  await expect(activity.locator("tbody")).toContainText("展示量 0.002");
  await cancel.click();
  await expect(cancel).toHaveCount(0);
  await mode.selectOption("twap");
  await ticket.getByLabel(/委托价格/).fill("200000");
  await ticket.getByLabel(/拆分笔数/).fill("5");
  await ticket.getByLabel(/释放间隔/).fill("60");
  await size.fill("0.01");
  await expect(ticket.locator(".estimate")).toContainText("0.002 BTC");
  await checkWidth();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("advanced.png"), fullPage: true });
  // Observe the exchange acceptance separately from the subsequent wallet refresh.
  const accepted = page.waitForResponse(r => r.request().method() === "POST"
    && new URL(r.url()).pathname === "/api/v1/exchange/orders");
  await buy.click();
  const receipt = await accepted;
  expect(receipt.ok()).toBeTruthy();
  expect((await receipt.json()).execution.plan).toMatchObject({ twap_slices: 5, released_slices: 1 });
  await expect(activity.locator("tbody")).toContainText("1/5");
  await expect(activity.locator("tbody")).toContainText("0.008");
  await expect(history).toHaveCount(0);
  await expect(cancel).toBeVisible();
  await expect(activity.locator("tbody")).toContainText("下次释放");

  await page.goto("/orders?status=PARTIAL");
  const orders = page.locator(".order-list");
  await expect(orders.locator("tbody")).toContainText("TWAP");
  await expect(orders.locator("tbody")).toContainText("部分成交");
  await orders.getByRole("button", { name: "详情" }).click();
  const details = page.getByRole("dialog", { name: "订单详情" });
  await expect(details).toContainText("已释放 / 拆分笔数");
  await expect(details).toContainText("60 秒");
  await checkWidth();
  await details.getByRole("button", { name: "关闭", exact: true }).click();
  await orders.getByRole("button", { name: "撤单" }).click();
  await expect(orders).toContainText("暂无记录");
  expect(errors).toEqual([]);
});
