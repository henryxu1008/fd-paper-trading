import { expect, test, type Page } from "@playwright/test";

async function register(page: Page) {
  await page.goto("/register");
  await page.getByLabel("邮箱").fill("paper-" + crypto.randomUUID() + "@example.com");
  await page.getByLabel("密码").fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册" }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator(".stream-on")).toHaveCount(1);
}

test("reserve and cancel a limit, protect an isolated position and settle both halves", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await register(page);
  await page.goto("/futures/BTCUSDT");
  const order = page.locator("#order");
  const activity = page.locator(".activity");
  const dialog = page.getByRole("dialog");
  const buy = order.getByRole("button", { name: "模拟开多 BTC" });
  await order.getByRole("button", { name: "限价单" }).click();
  await order.getByLabel(/委托价格/).fill("10000");
  await order.getByPlaceholder("0.00").fill("0.002");
  await buy.click();
  const cancel = activity.getByRole("button", { name: "撤单" });
  await cancel.click();
  await expect(cancel).toHaveCount(0);
  await expect(order.getByRole("link", { name: /10,000/ })).toBeVisible();
  await order.getByRole("button", { name: "市价单" }).click();
  await order.getByPlaceholder("0.00").fill("0.002");
  await buy.click();
  await activity.getByRole("button", { name: "追加保证金" }).click();
  await dialog.getByLabel(/追加金额/).fill("15");
  await dialog.getByRole("button", { name: "确认追加保证金" }).click();
  await expect(dialog).toHaveCount(0);
  await activity.getByRole("button", { name: "止盈止损" }).click();
  await dialog.getByLabel(/移动止损/).fill("3");
  await dialog.getByRole("button", { name: "保存设置" }).click();
  await expect(activity.locator(".risk-summary")).toContainText("3%");
  await page.goto("/wallet?tab=futures");
  const close = activity.getByRole("button", { name: "平仓", exact: true });
  await close.click();
  await dialog.getByRole("button", { name: "50%", exact: true }).click();
  await expect(dialog.getByLabel(/平仓数量/)).toHaveValue("0.001");
  await dialog.getByRole("button", { name: "确认平仓" }).click();
  await expect(dialog).toHaveCount(0);
  await close.click();
  await expect(dialog.getByLabel(/平仓数量/)).toHaveValue("0.001");
  await dialog.getByRole("button", { name: "确认平仓" }).click();
  await expect(close).toHaveCount(0);
  await activity.getByRole("button", { name: "资金流水" }).click();
  await expect(activity.getByRole("button", { name: /部分平仓/ })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  expect(errors).toEqual([]);
});

test("public playback is read-only and the account stream needs a valid token", async ({ page }, info) => {
  await page.goto("/trade/BTCUSDT");
  await expect(page.locator(".stream-on")).toHaveCount(1);
  const publicFeed = await page.evaluate(async () => {
    const read = (token?: string) => new Promise<string>((resolve, reject) => {
      const socket = new WebSocket("ws://" + location.host + "/api/v1/exchange/stream?symbol=BTCUSDT");
      socket.onopen = () => socket.send(JSON.stringify({ type: "subscribe", token }));
      socket.onmessage = ({ data }) => {
        const message = JSON.parse(data);
        resolve(message.account ? "unexpected account" : message.market.detail.symbol);
        socket.close();
      };
      socket.onclose = event => resolve(String(event.code));
      socket.onerror = () => reject(new Error("Connection failed"));
    });
    return await Promise.all([read(), read("invalid")]);
  });
  expect(publicFeed).toEqual(["BTCUSDT", "4401"]);
  if (info.project.name === "mobile") await page.locator(".mobile-trade-tabs").getByText("图表").click();
  await page.getByRole("button", { name: "行情回放" }).click();
  const replay = page.getByRole("dialog", { name: "行情回放" });
  const slider = replay.getByRole("slider");
  await expect(slider).toHaveAttribute("max", "299");
  await slider.press("Home");
  await expect(slider).toHaveValue("0");
  await replay.getByRole("button", { name: "播放" }).click();
  await expect(slider).not.toHaveValue("0");
  await replay.getByRole("button", { name: "暂停" }).click();
  await replay.getByRole("button", { name: "关闭" }).click();
  await expect(replay).toHaveCount(0);
  await expect(page.locator(".stream-on")).toHaveCount(1);
});
