import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("save a walk-forward portfolio, compare versions and replay one market without funding", async ({ page }, info) => {
  await registerForExchange(page, "/register", crypto.randomUUID());
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));

  await page.goto("/strategies");
  await page.locator(".strategy-links").getByRole("link", { name: "专业量化回测" }).click();
  await page.getByRole("button", { name: "ETHUSDT", exact: true }).click();
  await page.getByLabel("快线周期", { exact: true }).fill("5,10");
  await page.getByRole("button", { name: "运行并保存" }).click();
  await expect(page.getByRole("heading", { name: "样本外结果" })).toBeVisible({ timeout: 20000 });
  await expect(page.locator(".research-chart canvas").first()).toBeVisible();
  await expect(page.locator(".research-months dt").first()).toBeVisible();
  await page.getByRole("button", { name: "回撤 · %" }).click();
  await expect(page.locator(".research-chart canvas").first()).toBeVisible();
  await page.getByRole("button", { name: "参数优化" }).click();
  await expect(page.locator(".research-output .records").first().locator("tbody tr")).toHaveCount(4);
  await page.getByRole("button", { name: "成交偏差" }).click();
  await expect(page.getByText("0 / 0", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "样本内", exact: true }).click();
  await page.getByRole("button", { name: "运行并保存" }).click();
  await expect(page.getByRole("heading", { name: "样本内结果" })).toBeVisible({ timeout: 15000 });
  await page.reload();
  await page.getByLabel("对比报告").selectOption({ index: 1 });
  await expect(page.getByText("下方第二行显示对比值")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("research.png"), fullPage: true });

  await page.getByLabel("交易对", { exact: true }).selectOption("ETHUSDT");
  const replay = page.waitForResponse(r => r.url().endsWith("/exchange/strategies/backtest") && r.status() === 200);
  await page.getByRole("link", { name: "带入策略中心" }).click();
  await replay;
  await expect(page.getByRole("combobox", { name: "交易对", exact: true })).toHaveValue("ETHUSDT");
  await expect(page.getByLabel(/策略预算/)).toHaveValue("500");
  await expect(page.getByRole("button", { name: "启动策略" })).toBeEnabled();
  await page.getByRole("button", { name: /我的策略/ }).click();
  await expect(page.getByText("还没有运行中的策略。")).toBeVisible();
  expect(errors).toEqual([]);
});

test("hold out one test window, inspect each strategy and reproduce a frozen portfolio", async ({ page }, info) => {
  await registerForExchange(page, "/register", crypto.randomUUID());
  const posts: string[] = [];
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (request.method() === "POST" && path.startsWith("/api/v1/exchange/")) posts.push(path);
  });
  await page.goto("/research");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const run = async (name: string) => {
    const response = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/exchange/research"));
    await button(name).click();
    const res = await response;
    expect(res.ok()).toBeTruthy();
    return res.json();
  };
  await button("添加策略").click();
  const second = page.getByRole("group", { name: "策略 #2" });
  await second.getByLabel("策略模板").selectOption("dca");
  await second.getByLabel(/买入间隔/).fill("6, 12");
  await second.getByLabel(/权重/).fill("40");
  await button("单次样本外").click();
  await expect(page.getByLabel("验证窗口（根）")).toHaveValue("360");
  const original = await run("运行并保存");
  expect(original.result.members).toHaveLength(2);
  await expect(page.getByRole("heading", { name: "过拟合风险" })).toBeVisible();
  await expect(page.getByRole("link", { name: "带入策略中心" })).toHaveCount(0);
  await page.getByRole("button", { name: /#2 定期买入/ }).click();
  await button("参数优化").click();
  const rows = page.locator(".research-output .records");
  await expect(rows.first().locator("tbody tr")).toHaveCount(1);
  await expect(rows.last().locator("tbody tr")).toHaveCount(2);
  await page.locator(".research-data summary").click();
  await expect(page.locator(".research-data")).toContainText(original.result.dataset[0].fingerprint);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await page.getByLabel(/手续费/).fill("25");
  const replay = await run("固定数据复算");
  expect(replay.settings).toEqual({ ...original.settings, replay_of: original.id });
  expect(replay.fingerprint).toBe(original.fingerprint);
  expect(replay.result.stats).toEqual(original.result.stats);
  await expect(page.getByText("复算来源 · v1")).toBeVisible();
  expect(posts).toEqual(["/api/v1/exchange/research", "/api/v1/exchange/research"]);
});
