import { expect, test, type Page } from "@playwright/test";

async function register(page: Page) {
  await page.goto("/register");
  await page.getByLabel("邮箱").fill("paper-" + crypto.randomUUID() + "@example.com");
  await page.getByLabel("密码").fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册" }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
}

test("reserve and cancel a limit, protect an isolated position and settle both halves", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await register(page);
  await page.goto("/futures/BTCUSDT");
  const order = page.locator("#order");
  const activity = page.locator(".activity");
  const dialog = page.getByRole("dialog");
  const buy = order.getByRole("button", { name: "开多 BTC" });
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
  if (info.project.use.isMobile) {
    const tabs = page.locator(".mobile-trade-tabs");
    await order.getByPlaceholder("0.00").fill("0.005");
    await tabs.getByText("图表").click();
    await tabs.getByRole("button", { name: /持仓/ }).click();
    await expect(order).toBeHidden();
    await expect(activity.getByRole("button", { name: "平仓", exact: true })).toBeVisible();
    await tabs.getByText("交易", { exact: true }).click();
    await expect(order.getByPlaceholder("0.00")).toHaveValue("0.005");
  }
  await page.goto("/wallet?tab=futures");
  const close = activity.getByRole("button", { name: "平仓", exact: true });
  await close.click();
  await dialog.getByRole("button", { name: "50%", exact: true }).click();
  await expect(dialog.getByLabel(/平仓数量/)).toHaveValue("0.001");
  await expect(dialog.getByText("预计净损益")).toBeVisible();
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
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
  const publicFeed = await page.evaluate(async () => {
    const read = (token?: string) => new Promise<string>((resolve, reject) => {
      const socket = new WebSocket("ws://" + location.host + "/api/v1/exchange/stream?symbol=BTCUSDT");
      const timer = window.setTimeout(() => {
        reject(new Error("No stream frame or close code"));
        socket.close();
      }, 10_000);
      socket.onopen = () => socket.send(JSON.stringify({ type: "subscribe", token }));
      socket.onmessage = ({ data }) => {
        window.clearTimeout(timer);
        try {
          const message = JSON.parse(data);
          resolve(message.account ? "unexpected account" : "market:" + message.market.detail.symbol);
        } catch (error) {
          reject(error);
        } finally {
          socket.close();
        }
      };
      // WebKit can signal error before a valid 4401 close. Like useStream,
      // wait for the close code. An abnormal close (1006) must still fail.
      socket.onclose = event => {
        window.clearTimeout(timer);
        resolve("closed:" + event.code);
      };
    });
    return await Promise.all([read(), read("invalid")]);
  });
  expect(publicFeed).toEqual(["market:BTCUSDT", "closed:4401"]);
  if (info.project.use.isMobile) await page.locator(".mobile-trade-tabs").getByText("图表").click();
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
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
});

test("copy a funded demo position, pause, resume, settle and trace the fills", async ({ page }, info) => {
  await register(page);
  await page.goto("/copy-trading");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  await button("自动跟单 Kai").click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel(/跟单预算/).fill("500");
  await modal.getByRole("button", { name: "固定金额" }).click();
  await modal.getByLabel(/每笔上限/).fill("100");
  await modal.getByLabel(/止损/).fill("30");
  await modal.getByLabel(/同步已有持仓/).check();
  await modal.getByRole("button", { name: "启用并买入" }).click();
  await expect(modal).toHaveCount(0);
  await expect(page.locator(".copy-row")).toContainText("跟单中");
  await expect(page.locator(".copy-row")).toContainText("1 / ");
  await button("我的跟单 (1)").click();
  await expect(button("我的跟单 (1)")).toHaveAttribute("aria-pressed", "true");
  await expect(button("我的关注 (0)")).toBeVisible();
  await page.locator(".copy-row .copy-performance summary").click();
  await expect(page.locator(".copy-row .copy-performance")).toContainText("下次信号检查");
  await button("暂停").click();
  await expect(page.locator(".copy-row")).toContainText("已暂停");
  await page.reload();
  await button("恢复").click();
  await expect(page.locator(".copy-row")).toContainText("跟单中");
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("plans.png") });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await button("结束跟单").click();
  await modal.getByRole("button", { name: "确认结束跟单" }).click();
  await expect(page.locator(".copy-row")).toHaveCount(0);
  await page.goto("/wallet?tab=history&section=copy&leader=kai");
  await expect(button("跟单结算 · kai")).toBeVisible();
  await page.locator(".ledger-event").filter({ hasText: "跟单买入" }).click();
  await expect(modal).toContainText("跟单编号");
  await expect(modal).toContainText("逐档成交");
});

test("funding, internal transfers, conversion, export and confirmed reset", async ({ page }, info) => {
  await register(page);
  await page.goto("/wallet");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const balance = page.locator(".wh-equity strong");
  const movement = async (name: string, value: string) => {
    await button(name).click();
    await dialog.getByLabel(/金额/).fill(value);
    await dialog.getByRole("button", { name: "确认" + name }).click();
    await expect(dialog).toHaveCount(0);
  };
  await movement("增加账户额度", "300");
  await expect(balance).toHaveText("10,300.0000");
  await button("划入交易账户").click();
  await expect(dialog.getByLabel(/金额/)).toHaveValue("300");
  await expect(dialog.getByText("操作后交易账户")).toBeVisible();
  await dialog.getByLabel(/金额/).fill("150");
  await dialog.getByRole("button", { name: "确认划转" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("link", { name: "选择交易品种" })).toBeVisible();
  await expect(page.locator(".balance-grid")).toContainText("10,150");
  await movement("扣减账户额度", "50");
  await expect(balance).toHaveText("10,250.0000");
  await button("兑换").click();
  await dialog.getByRole("combobox", { name: "兑换为", exact: true }).selectOption("JPY");
  await dialog.getByLabel(/金额/).fill("100");
  await expect(dialog).toContainText("15,000 JPY");
  await dialog.getByRole("button", { name: "确认兑换" }).click();
  await expect(page.locator(".currency-list")).toContainText("15,000");
  await expect(page.locator(".account-returns")).toContainText("0.0000");
  await expect(balance).toHaveText("10,250.0000");
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("assets.png") });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await button("兑换").click();
  await dialog.getByRole("combobox", { name: "从", exact: true }).selectOption("JPY");
  await dialog.getByRole("button", { name: "100%" }).click();
  await dialog.getByRole("button", { name: "确认兑换" }).click();
  await expect(page.locator(".currency-list")).toHaveCount(0);
  await button("资金流水").click();
  await page.getByLabel("流水分类").selectOption("assets");
  const download = page.waitForEvent("download");
  await button("导出 CSV").click();
  const file = await download;
  expect(file.suggestedFilename()).toBe("fd-paper-assets.csv");
  expect(await file.failure()).toBeNull();
  await button("重置账户额度").click();
  await expect(dialog.getByRole("button", { name: "确认重置" })).toBeDisabled();
  await dialog.getByLabel("输入确认词").fill("RESET");
  await dialog.getByRole("button", { name: "确认重置" }).click();
  await expect(balance).toHaveText("10,000.0000");
  await expect(page.locator(".ledger-event").filter({ hasText: "重置账户额度" })).toBeVisible();
});


test("fills notify the owner and a price alert survives reload until removed", async ({ page }, info) => {
  await register(page);
  const mobile = info.project.use.isMobile;
  const order = page.locator("#order");
  await order.getByRole("button", { name: "市价单" }).click();
  await order.getByPlaceholder("0.00").fill("0.002");
  await order.getByRole("button", { name: "买入 BTC" }).click();
  const bell = page.locator(mobile ? '.mobile-dock a[href="/messages"]' : ".inbox-bell");
  await expect(bell.locator(".inbox-count")).toHaveText("1");
  await page.getByRole("link", { name: "设置价格提醒" }).click();
  await expect(page.getByRole("combobox", { name: "交易对", exact: true })).toHaveValue("BTCUSDT");
  const target = page.getByRole("textbox", { name: "目标价" });
  const create = page.getByRole("button", { name: "创建提醒" });
  await target.fill("1");
  await expect(create).toBeDisabled();
  await target.fill("95000");
  await create.click();
  const remove = page.getByRole("button", { name: /删除提醒 BTC/ });
  await expect(remove).toBeVisible();
  await page.reload();
  await expect(remove).toBeVisible();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("alerts.png") });
  await remove.click();
  await expect(page.locator(".inbox-alerts")).toContainText("暂无价格提醒");
  if (mobile) await page.getByRole("button", { name: "消息列表" }).click();
  await expect(page.locator(".inbox-row.unread")).toBeVisible();
  await expect(page.locator(".inbox-row.unread")).toContainText("现货买入");
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("inbox.png") });
  await page.getByRole("button", { name: "标为已读" }).click();
  await expect(bell.locator(".inbox-count")).toHaveCount(0);
  await page.getByRole("button", { name: /仅未读/ }).click();
  await expect(page.locator(".inbox-feed")).toContainText("暂无未读消息");
  await page.getByRole("button", { name: /仅未读/ }).click();
  await page.locator(".inbox-row").getByRole("link", { name: /资金流水/ }).click();
  await expect(page.getByLabel("交易对筛选")).toHaveValue("BTCUSDT");
  await expect(page.locator(".ledger-event")).toHaveCount(1);
  await bell.click();
  await page.reload();
  await expect(page.locator(".inbox-row")).toBeVisible();
  await expect(page.locator(".inbox-row.unread")).toHaveCount(0);
});

test("new locales persist across reloads and the signed-in shell fits narrow screens", async ({ page }, info) => {
  await register(page);
  await page.goto("/messages");
  const selector = page.getByLabel("Language", { exact: true });
  for (const [locale, title] of [["ja", "通知センター"], ["zh-TW", "訊息中心"], ["en", "Messages"]]) {
    await selector.selectOption(locale);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", locale);
    await expect(page.locator(".message-center h1")).toHaveText(title);
    for (const width of info.project.use.isMobile ? [320, 375, 430, 516, 667] : [768, 951, 960, 1151, 1241, 1280, 1440]) {
      await page.setViewportSize({ width, height: 800 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
  }
});
