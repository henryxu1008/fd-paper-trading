import { execFileSync } from "node:child_process";
import { expect, test, type Page, type TestInfo } from "@playwright/test";

function account() {
  return { email: "test-" + crypto.randomUUID() + "@example.invalid", password: crypto.randomUUID() };
}

async function openSupport(page: Page, identity: ReturnType<typeof account>) {
  await page.goto("/login");
  await page.getByLabel("邮箱").fill(identity.email);
  await page.getByLabel("密码", { exact: true }).fill(identity.password);
  await page.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
  await page.goto("/support");
  await expect(page.getByRole("heading", { name: "在线客服" })).toBeVisible();
}

async function check(page: Page, info: TestInfo, screen: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(screen + ".png") });
}

test("customer and operator exchange replies, resolve, reopen and close a ticket", async ({ page, context, request }, info) => {
  const customer = account();
  const operator = account();
  for (const data of [customer, operator]) {
    expect((await request.post("/api/v1/auth/register", { data })).status()).toBe(201);
  }
  const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
  execFileSync(python, ["-m", "fd_paper_trading.paper_exchange.admin_cli", "--grant", "--email", operator.email],
    { cwd: "..", env: { ...process.env, PAPER_DATABASE_URL: process.env.FD_EXCHANGE_TEST_URL } });

  const title = "查看练习订单 " + crypto.randomUUID().slice(0, 8);
  const question = "在哪里可以查看已成交的订单？";
  const answer = "请打开订单中心，选择历史成交。";
  const followup = "也可以查看昨天的订单吗？";
  await openSupport(page, customer);
  // First use initializes the isolated django-helpdesk schema. Wait for the
  // customer's actual inbox before measuring the ticket-create response.
  await expect(page.getByText("暂无工单", { exact: true })).toBeVisible({ timeout: 20000 });
  await expect(page.getByRole("link", { name: "客服工作台" })).toHaveCount(0);
  await page.getByRole("button", { name: "新建工单" }).click();
  await page.getByLabel("问题分类").selectOption("trading");
  await page.getByLabel("工单标题").fill(title);
  await page.getByLabel("问题描述").fill(question);
  await page.getByRole("button", { name: "提交工单" }).click();
  await expect(page.getByRole("log")).toContainText(question);
  await expect(page.locator(".desk-subject")).toContainText("待接单");

  const desk = await context.newPage();
  await openSupport(desk, operator);
  await desk.getByRole("link", { name: "客服工作台" }).click();
  await expect(desk.getByRole("heading", { name: "客服工作台" })).toBeVisible();
  await desk.locator(".ticket-row").filter({ hasText: title }).click();
  await expect(desk.getByRole("log")).toContainText(question);
  await desk.getByLabel("回复内容").fill(answer);
  await desk.getByRole("button", { name: "接单", exact: true }).click();
  await expect(desk.locator(".desk-subject")).toContainText("我接手的");
  await expect(desk.getByLabel("回复内容")).toHaveValue(answer);
  await desk.getByRole("button", { name: "回复并解决" }).click();
  await expect(desk.locator(".desk-subject")).toContainText("已解决");
  await check(desk, info, "support-operator");

  // Switch tabs without a reload to exercise automatic thread updates in each direction.
  await page.bringToFront();
  await expect(page.getByRole("log")).toContainText(answer, { timeout: 12000 });
  await expect(page.locator(".desk-subject")).toContainText("已解决");
  await check(page, info, "support-customer");
  await page.getByRole("button", { name: "重开工单" }).click();
  await expect(page.locator(".desk-subject")).toContainText("处理中");
  await page.getByLabel("回复内容").fill(followup);
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect(page.getByRole("log")).toContainText(followup);

  await desk.bringToFront();
  await expect(desk.getByRole("log")).toContainText(followup, { timeout: 12000 });
  await expect(desk.locator(".desk-subject")).toContainText("处理中");
  await desk.getByLabel("回复内容").fill("可以，请在日期筛选中选择昨天。");
  await desk.getByRole("button", { name: "发送", exact: true }).click();
  await expect(desk.getByRole("log")).toContainText("日期筛选");
  await page.bringToFront();
  await expect(page.getByRole("log")).toContainText("日期筛选", { timeout: 12000 });
  await page.getByRole("button", { name: "关闭工单" }).click();
  await expect(page.locator(".desk-subject")).toContainText("已关闭");
  await expect(page.getByLabel("回复内容")).toHaveCount(0);
  if (info.project.use.isMobile) await page.getByRole("button", { name: "工单列表" }).click();
  await page.getByLabel("筛选工单").selectOption("done");
  await expect(page.locator(".ticket-row").filter({ hasText: title })).toContainText("已关闭");
});
