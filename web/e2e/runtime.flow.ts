import { openAdminSection } from "./adminMenu";
import { execFileSync } from "node:child_process";
import { test, expect } from "@playwright/test";

test("an operator can inspect job health, drill into a trace and export metrics", async ({ page, request }, info) => {
  const data = { email: "ops-" + crypto.randomUUID() + "@example.invalid", password: crypto.randomUUID() };
  expect((await request.post("/api/v1/auth/register", { data })).status()).toBe(201);
  const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
  execFileSync(python, ["-m", "fd_paper_trading.paper_exchange.admin_cli", "--grant", "--email", data.email],
    { cwd: "..", env: { ...process.env, PAPER_DATABASE_URL: process.env.FD_EXCHANGE_TEST_URL } });
  await page.goto("/login");
  await page.getByLabel("邮箱", { exact: true }).fill(data.email);
  await page.getByLabel("密码", { exact: true }).fill(data.password);
  await page.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.locator("#order")).toBeVisible();
  await page.goto("/admin");
  await openAdminSection(page, "运行监控");
  const runtime = page.locator(".runtime-panel");
  await expect(runtime.getByRole("heading", { name: "任务调度" })).toBeVisible();
  await expect(runtime.locator(".runtime-jobs")).toContainText("资金对账");
  await expect(runtime.locator(".runtime-jobs")).toContainText("后台撮合");
  await expect(runtime).toContainText("内置对账");
  await expect(runtime).toContainText("对账心跳");
  await expect(runtime).toContainText("排队任务");
  await runtime.getByRole("button", { name: "请求链路" }).click();
  const spans = runtime.locator(".runtime-traces li");
  await spans.filter({ hasText: "GET /admin/overview" }).first().getByRole("button").click();
  await expect(runtime.getByLabel("链路编号")).toHaveValue(/^[0-9a-f]{32}$/);
  await expect(runtime.getByText("GET /admin/overview")).toHaveCount(1);
  await expect(runtime).not.toContainText(data.email);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await runtime.screenshot({ path: info.outputPath("jobs.png") });
  const metrics = page.waitForResponse(r => r.url().endsWith("/exchange/admin/metrics"));
  await runtime.getByRole("button", { name: "导出指标" }).click();
  const body = await (await metrics).text();
  expect(body).toContain("paper_operation_seconds");
  expect(body).toContain("paper_service_alert");
  expect(body).not.toContain(data.email);
});
