import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("inspect a private analysis and replay an assistant draft without funding it", async ({ page }, info) => {
  await page.goto("/assistant?symbol=ETHUSDT");
  await expect(page).toHaveURL(/\/login/);
  await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/assistant?symbol=ETHUSDT");
  const root = page.locator(".assistant-page");
  const answer = root.locator(".ai-answer");
  await expect(root.getByLabel("默认品种")).toHaveValue("ETHUSDT");
  await root.getByRole("button", { name: /行情解读/ }).click();
  await expect(answer.getByText("标记价", { exact: true })).toBeVisible({ timeout: 20000 });
  await expect(answer.locator(".ai-refs a")).toHaveAttribute("href", "/trade/ETHUSDT");
  await root.getByRole("button", { name: "新问题" }).click();
  await root.getByRole("button", { name: /分析我的持仓风险/ }).click();
  await expect(answer).toContainText("目前没有持仓");
  await root.getByLabel("你的问题").fill("复盘最近 7 天交易");
  await root.getByRole("button", { name: "提问", exact: true }).click();
  await expect(answer).toContainText("这段时间没有成交");
  await root.getByRole("button", { name: "清空记录" }).click();
  await expect(root.locator(".ai-history")).toHaveCount(0);
  await root.getByLabel("你的问题").fill("生成双均线 5/20 策略，预算 750 USDT");
  await root.getByRole("button", { name: "提问", exact: true }).click();
  await expect(answer.getByRole("heading", { name: /均线交叉/ })).toBeVisible();
  await expect(answer).toContainText("750 USDT");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("assistant.png"), fullPage: true });

  const replay = page.waitForResponse(r => r.url().endsWith("/exchange/strategies/backtest") && r.status() === 200);
  await answer.getByRole("link", { name: "带入策略中心回测" }).click();
  await replay;
  await expect(page.getByRole("combobox", { name: "交易对", exact: true })).toHaveValue("ETHUSDT");
  await expect(page.getByLabel(/策略预算/)).toHaveValue("750");
  await expect(page.getByLabel(/^快线周期/)).toHaveValue("5");
  await expect(page.getByLabel(/^慢线周期/)).toHaveValue("20");
  await page.getByRole("button", { name: /我的策略/ }).click();
  await expect(page.getByText("还没有运行中的策略。")).toBeVisible();
});

test("trace a paper fill to its evidence and review without issuing commands", async ({ page }, info) => {
  await registerForExchange(page, "/register", crypto.randomUUID());
  const ticket = page.locator("#order");
  await ticket.getByRole("combobox", { name: "执行方式" }).selectOption("FOK");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.0001");
  await ticket.getByRole("button", { name: "模拟买入 BTC" }).click();
  await expect(page.locator(".activity tbody")).toContainText("0.0001");
  const posts: string[] = [];
  page.on("request", req => {
    const path = new URL(req.url()).pathname;
    if (req.method() === "POST" && path.startsWith("/api/v1/exchange/")) posts.push(path);
  });
  await page.goto("/order-center?environment=paper");
  const row = page.locator(".order-center .oc-row");
  await row.click();
  await page.getByRole("link", { name: "请助手分析此单" }).click();
  const root = page.locator(".assistant-page");
  const answer = root.locator(".ai-answer");
  const reference = await root.locator(".ai-selected code").innerText();
  expect(posts).toEqual([]);
  await root.getByRole("button", { name: "提问", exact: true }).click();
  await expect(answer.locator(".ai-records")).toContainText(reference, { timeout: 20000 });
  await expect(answer.locator(".ai-records")).toContainText("成交均价");
  await answer.getByRole("link", { name: "查看订单", exact: true }).click();
  await expect(page).toHaveURL(url => url.searchParams.get("q") === reference && url.searchParams.get("environment") === "paper");
  await expect(row).toHaveCount(1);
  await page.goto("/assistant");
  await root.getByRole("button", { name: /分析最近 7 天交易异常/ }).click();
  await expect(answer).toContainText("抽查订单数");
  await root.getByRole("button", { name: "新问题" }).click();
  await root.getByRole("button", { name: /生成最近 7 天复盘报告/ }).click();
  await expect(answer).toContainText("当前无法比较");
  await expect(answer).toContainText("成交天数");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await answer.getByRole("link", { name: "查看当日复盘" }).click();
  await expect(page).toHaveURL(url => url.pathname === "/review" && !!url.searchParams.get("start")
    && url.searchParams.get("start") === url.searchParams.get("end"));
  expect(posts).toEqual(Array(3).fill("/api/v1/exchange/assistant"));
});
