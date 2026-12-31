import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";

function account() {
  return { email: "ops-" + crypto.randomUUID() + "@example.invalid", password: crypto.randomUUID() };
}

async function signIn(page: Page, identity: ReturnType<typeof account>) {
  await page.goto("/login");
  await page.getByLabel("邮箱", { exact: true }).fill(identity.email);
  await page.getByLabel("密码", { exact: true }).fill(identity.password);
  await page.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.locator("#order")).toBeVisible();
}

async function approve(page: Page, password: string) {
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("操作原因").fill("Publish practice event");
  await dialog.getByLabel(/^(管理员密码|当前密码)$/).fill(password);
  await dialog.getByRole("button", { name: "确认操作" }).click();
  await expect(dialog).toHaveCount(0);
}

test("delegate event publishing, enroll a member and inspect aggregate analytics", async ({ page, request, context }, info) => {
  test.setTimeout(90_000);
  const admin = account(), editor = account(), visitor = account();
  for (const data of [admin, editor, visitor]) {
    expect((await request.post("/api/v1/auth/register", { data })).status()).toBe(201);
  }
  const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
  execFileSync(python, ["-m", "fd_paper_trading.paper_exchange.admin_cli", "--grant", "--email", admin.email],
    { cwd: "..", env: { ...process.env, PAPER_DATABASE_URL: process.env.FD_EXCHANGE_TEST_URL } });

  await signIn(page, admin);
  await page.goto("/admin");
  await page.getByLabel("搜索邮箱").fill(editor.email);
  await page.locator(".operator-tools").getByRole("button", { name: "搜索", exact: true }).click();
  const row = page.locator(".operator-user").filter({ hasText: editor.email });
  await row.getByRole("button", { name: "分配角色" }).click();
  await page.getByLabel("新角色").selectOption("operator");
  await approve(page, admin.password);
  await expect(row).toContainText("运营专员");

  const operator = await context.newPage();
  await signIn(operator, editor);
  await operator.goto("/account");
  await operator.getByRole("link", { name: "管理后台" }).click();
  await operator.getByRole("button", { name: "新建活动" }).click();
  await expect(operator.getByRole("button", { name: "用户管理" })).toHaveCount(0);
  const title = "交易练习练习 " + crypto.randomUUID().slice(0, 8);
  const dialog = operator.getByRole("dialog");
  await dialog.getByLabel("标题").fill(title);
  await dialog.getByLabel("正文").fill("报名参加，独立练习。");
  await dialog.getByRole("checkbox").check();
  await approve(operator, editor.password);
  await expect(operator.locator(".gov-board")).toContainText(title);

  const member = await context.newPage();
  await signIn(member, visitor);
  await member.goto("/activities");
  const entry = member.locator(".gov-row").filter({ hasText: title });
  await entry.getByRole("button", { name: "报名活动" }).click();
  await expect(entry.getByRole("button", { name: "已报名" })).toBeDisabled();
  await member.goto("/admin");
  await expect(member.locator(".empty")).toContainText("仅管理员");

  await operator.getByRole("button", { name: "经营分析" }).click();
  await expect(operator.locator(".gov-analytics")).toContainText("活动报名账户");
  await expect(operator.getByRole("button", { name: "导出 CSV" })).toHaveCount(0);
  await page.getByRole("button", { name: "经营分析" }).click();
  await page.getByLabel("统计窗口").selectOption("30");
  await expect(page.locator(".gov-analytics tbody tr")).toHaveCount(30);
  await page.getByRole("button", { name: "用户行为", exact: true }).click();
  await expect(page.locator(".gov-metrics")).toContainText("首次成交账户");
  await page.getByRole("button", { name: "委托与策略", exact: true }).click();
  await expect(page.locator(".gov-metrics")).toContainText("有成交的委托");
  const evidence = page.locator(".gov-evidence");
  await evidence.locator("summary").click();
  await expect(evidence).toContainText("笔数和费用合计一致");
  const snapshot = (await evidence.locator("p code").innerText()).trim();
  expect(snapshot).toMatch(/^[0-9a-f]{64}$/);
  const result = page.waitForResponse(r => r.url().includes("/admin/analytics.csv?days=30"));
  await page.getByRole("button", { name: "导出 CSV" }).click();
  const csv = await (await result).text();
  expect(csv).toContain("participants");
  expect(csv).toContain("returning_traders");
  expect(csv).toContain(snapshot);
  expect(csv).not.toContain(visitor.email);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("analytics.png") });
  await page.getByRole("button", { name: "运行监控", exact: true }).click();
  const release = page.locator(".site-release");
  await release.locator("summary").first().click();
  await expect(release.getByText("仍需现场核验", { exact: true })).toBeVisible();
  await expect(release.getByText(/仿真设备记录/)).toContainText("缺少记录");
  await expect(release.locator(".live-line").filter({ hasText: /^真机验收/ })).toContainText("缺少记录");
  await release.locator("summary").first().click();
  const quality = page.getByRole("region", { name: "服务质量" });
  await expect(quality).toContainText("P95 延迟");
  await quality.getByRole("button", { name: /核对请求样本/ }).click();
  await expect(quality.getByRole("listitem").first()).toBeVisible();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("quality.png") });
  const trace = quality.locator("li button").first();
  const traceId = await trace.getAttribute("title");
  await trace.click();
  await expect(page.getByLabel("链路编号")).toHaveValue(traceId!);
  const metrics = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出指标", exact: true }).click();
  expect(await (await metrics).failure()).toBeNull();
  await page.getByRole("button", { name: "操作审计", exact: true }).click();
  await expect(page.locator(".operator-console tbody")).toContainText("导出运行指标");
  await expect(page.locator(".operator-console tbody")).toContainText(snapshot);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await member.close();
  await operator.close();
});
