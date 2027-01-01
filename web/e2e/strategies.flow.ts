import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

async function register(page: Page) {
  await registerForExchange(page, "/register", crypto.randomUUID());
  await expect(page.locator("#order")).toBeVisible();
}

async function checkWidth(page: Page, info: TestInfo, name: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(name + ".png") });
}

test("publish only future paper fills, copy a capped contract and withdraw consent", async ({ page, context }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await register(page);
  await page.goto("/copy-trading?tab=fills");
  await page.getByRole("button", { name: "公开我的站内成交" }).click();
  const grant = page.getByRole("dialog");
  await expect(grant.getByRole("button", { name: "确认公开" })).toBeDisabled();
  await grant.getByLabel("品种").selectOption("BTCUSDT");
  await grant.getByRole("checkbox").check();
  await grant.getByLabel("交易产品").selectOption("futures");
  await expect(grant.getByRole("checkbox")).not.toBeChecked();
  await grant.getByRole("checkbox").check();
  await grant.getByRole("button", { name: "确认公开" }).click();
  await expect(page.locator(".channel-bar").first()).toContainText("我正在公开");
  const alias = (await page.locator(".channel-bar").first().innerText()).match(/Paper-[a-f0-9]{10}/)![0];
  const follower = await context.newPage();
  follower.on("pageerror", error => errors.push(error));
  await register(follower);
  await follower.goto("/copy-trading?tab=fills");
  await follower.locator(".demo-grid article").filter({ hasText: alias }).getByRole("button").click();
  const modal = follower.getByRole("dialog");
  await modal.getByLabel(/跟单预算/).fill("500");
  await modal.getByLabel(/单笔资金上限/).fill("600");
  const start = modal.getByRole("button", { name: "确认启用逐笔跟单" });
  await expect(start).toBeDisabled();
  await modal.getByLabel(/单笔资金上限/).fill("75");
  await modal.getByLabel("逐仓杠杆").selectOption("2");
  await start.click();
  const plan = follower.locator(".copy-row").filter({ hasText: alias });
  await expect(plan).toContainText("逐仓 2×");
  await page.goto("/futures/BTCUSDT");
  const ticket = page.locator("#order");
  await ticket.getByPlaceholder("0.00").fill("0.002");
  await ticket.getByRole("button", { name: "练习开多 BTC" }).click();
  await expect(plan).toContainText("1 / ", { timeout: 15000 });
  await plan.locator(".copy-performance summary").click();
  await expect(plan).toContainText("多仓");
  await checkWidth(follower, info, "copied-position");
  await page.goto("/copy-trading?tab=fills");
  await page.getByRole("button", { name: "停止公开" }).click();
  await grant.getByRole("button", { name: "确认停止公开" }).click();
  await expect(plan).toHaveCount(0, { timeout: 15000 });
  await expect(follower.getByText(/还没有使用练习金/)).toBeVisible();
  expect(errors).toEqual([]);
});

test("backtest a private strategy, share its signals and unwind another user's copy", async ({ page, context }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  await register(page);
  await page.goto("/strategies");
  const start = page.getByRole("button", { name: "启动交易练习" });
  await expect(start).toBeEnabled({ timeout: 12000 });
  await page.getByLabel("策略模板").selectOption("dca");
  await expect(start).toBeDisabled();
  await page.getByLabel(/买入间隔/).fill("6");
  await page.getByLabel(/每次买入/).fill("0.0005");
  await page.getByLabel(/策略预算/).fill("3000");
  const [backtest] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/exchange/strategies/backtest"
      && r.request().method() === "POST", { timeout: 12_000 }),
    page.getByRole("button", { name: "运行回测" }).click(),
  ]);
  expect(backtest.status()).toBe(200);
  await expect(start).toBeEnabled();
  await expect(page.locator(".strategy-result")).toContainText("定期买入");
  await expect(page.locator(".strategy-equity canvas").first()).toBeVisible();
  await checkWidth(page, info, "strategies");
  await start.click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel(/同步已有持仓/).check();
  await modal.getByRole("button", { name: "启用并练习买入" }).click();
  const plan = page.locator(".copy-row");
  await expect(plan).toContainText("运行中");
  await plan.getByRole("button", { name: "交易员入驻" }).click();
  const alias = "test_" + crypto.randomUUID().slice(0, 8);
  await modal.getByLabel("公开别名").fill(alias);
  const performance = modal.getByLabel(/公开练习绩效/);
  await expect(performance).not.toBeChecked();
  await performance.check();
  await modal.getByRole("button", { name: "确认公开策略" }).click();
  await expect(plan).toContainText(alias);
  await checkWidth(page, info, "published");

  const follower = await context.newPage();
  follower.on("pageerror", error => errors.push(error));
  await register(follower);
  await follower.goto("/copy-trading?tab=traders");
  await follower.getByLabel("搜索别名或交易对").fill(alias);
  const card = follower.locator(".community-grid article").filter({ hasText: alias });
  await expect(card).toContainText("持仓中");
  await follower.getByLabel("统计窗口").selectOption("7");
  await follower.getByLabel("排行依据").selectOption("followers");
  await expect(card.locator(".public-metrics")).toContainText("成交 / 卖出");
  await checkWidth(follower, info, "community");
  await follower.getByLabel("排行依据").selectOption("grade");
  await card.getByRole("button", { name: "收益核验" }).click();
  const copy = follower.getByRole("dialog");
  await expect(copy).toContainText("成交时最大回撤");
  await expect(copy).toContainText("7 天");
  await expect(copy).toContainText("未评级");
  await checkWidth(follower, info, "return-evidence");
  await copy.getByRole("button", { name: "关闭" }).click();
  await card.getByRole("button", { name: "自动跟单" }).click();
  await copy.getByLabel(/跟单预算/).fill("300");
  await copy.getByLabel(/每笔上限/).fill("50");
  await copy.getByLabel(/同步已有持仓/).check();
  await copy.getByRole("button", { name: "启用并练习买入" }).click();
  const following = follower.locator(".copy-row");
  await expect(following).toContainText(alias);
  await expect(following).toContainText("1 / ");
  await following.getByRole("button", { name: "跟单归因" }).click();
  await expect(copy).toContainText("同步初始持仓");
  await expect(copy.getByRole("link").first()).toHaveAttribute("href", /^\/orders\?order_id=copy-\d+$/);
  await checkWidth(follower, info, "copy-attribution");
  await copy.getByRole("button", { name: "关闭" }).click();
  await follower.reload();
  await expect(following).toContainText(alias);

  await plan.getByRole("button", { name: "撤下策略" }).click();
  await modal.getByRole("button", { name: "确认撤下" }).click();
  await expect(plan).toContainText("私人策略");
  await expect(following).toHaveCount(0, { timeout: 12000 });
  await follower.getByRole("button", { name: "已结束的跟单" }).click();
  await copy.getByRole("button", { name: new RegExp(alias) }).click();
  await expect(copy).toContainText("来源策略结束");
  await copy.getByRole("button", { name: "关闭" }).click();
  await follower.goto("/wallet?tab=history&section=copy");
  await expect(follower.locator(".ledger-event").filter({ hasText: "社区跟单卖出" })).toBeVisible();
  await follower.close();
  await plan.getByRole("button", { name: "结束策略" }).click();
  await modal.getByRole("button", { name: "确认结束策略" }).click();
  await expect(plan).toHaveCount(0);
  expect(errors).toEqual([]);
});
