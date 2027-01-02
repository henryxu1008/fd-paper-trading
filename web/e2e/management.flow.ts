import { openAdminSection } from "./adminMenu";
import { execFileSync } from "node:child_process";
import { expect, test, type Page, type TestInfo } from "@playwright/test";

function account() {
  return { email: "test-" + crypto.randomUUID() + "@example.invalid", password: crypto.randomUUID() };
}

async function authenticate(page: Page, identity: ReturnType<typeof account>, register = false) {
  await page.goto(register ? "/register" : "/login");
  await page.getByLabel("邮箱").fill(identity.email);
  await page.getByLabel("密码", { exact: true }).fill(identity.password);
  await page.locator(".auth-form").getByRole("button", { name: register ? "注册" : "登录", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
}

async function check(page: Page, info: TestInfo, screen: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath(screen + ".png") });
}

test("sign out a second device, recover once and change the password", async ({ page, context }, info) => {
  const person = account();
  await authenticate(page, person, true);
  const other = await context.newPage();
  await authenticate(other, person);
  await page.goto("/account");
  await expect(page.getByRole("link", { name: "管理后台" })).toHaveCount(0);
  await page.getByRole("link", { name: "安全中心" }).click();
  const dialog = page.getByRole("dialog");
  await expect(page.getByRole("button", { name: "退出此设备" })).toBeVisible();
  await check(page, info, "security");
  await page.getByRole("button", { name: "退出其他设备" }).click();
  await dialog.getByRole("button", { name: "确认退出" }).click();
  await expect(other).toHaveURL(/\/login/, { timeout: 12000 });
  await other.close();
  await page.getByRole("button", { name: "生成恢复码" }).click();
  await dialog.getByLabel("当前密码").fill(person.password);
  await dialog.getByRole("button", { name: "确认生成" }).click();
  const code = await dialog.locator(".recovery-code").innerText();
  await dialog.getByRole("button", { name: "我已保存" }).click();
  await page.goto("/account");
  const logout = page.waitForResponse(r => r.url().endsWith("/security/logout"));
  await page.locator(".account-home").getByRole("button", { name: "退出登录" }).click();
  expect((await logout).status()).toBe(204);
  await page.goto("/login");
  await page.getByRole("link", { name: "找回密码" }).click();
  await expect(page.getByRole("heading", { name: "找回密码" })).toBeVisible();
  await page.getByLabel("邮箱").fill(person.email);
  await page.getByLabel("恢复码", { exact: true }).fill(code);
  person.password = crypto.randomUUID();
  await page.getByLabel("新密码", { exact: true }).fill(person.password);
  await page.getByLabel("确认新密码").fill(person.password);
  await page.getByRole("button", { name: "重置密码" }).click();
  await expect(page).toHaveURL(/\/login/);
  await authenticate(page, person);
  await page.goto("/security");
  await page.getByRole("button", { name: "修改密码" }).click();
  await dialog.getByLabel("当前密码").fill(person.password);
  person.password = crypto.randomUUID();
  await dialog.getByLabel("新密码", { exact: true }).fill(person.password);
  await dialog.getByLabel("确认新密码").fill(person.password);
  await dialog.getByRole("button", { name: "确认修改" }).click();
  await expect(page).toHaveURL(/\/login/);
  // The protected screen retains its return path through reauthentication.
  await page.getByLabel("邮箱").fill(person.email);
  await page.getByLabel("密码", { exact: true }).fill(person.password);
  await page.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL(/\/security/);
  await expect(page.getByText("已修改密码")).toBeVisible();
});

test("local operator grants access, adjusts funding and audits a disable", async ({ page, request }, info) => {
  const operator = account();
  const person = account();
  for (const data of [operator, person]) {
    expect((await request.post("/api/v1/auth/register", { data })).status()).toBe(201);
  }
  // Only promote the new ephemeral identity in the database used by this test server.
  const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
  execFileSync(python, ["-m", "fd_paper_trading.paper_exchange.admin_cli", "--grant", "--email", operator.email],
    { cwd: "..", env: { ...process.env, PAPER_DATABASE_URL: process.env.FD_EXCHANGE_TEST_URL } });
  await authenticate(page, operator);
  await page.goto("/account");
  await page.getByRole("link", { name: "管理后台" }).click();
  const console = page.locator(".operator-console");
  await console.getByLabel("搜索邮箱").fill(person.email);
  await console.getByRole("button", { name: "搜索", exact: true }).click();
  await expect(console.locator(".operator-user")).toHaveCount(1);
  await check(page, info, "admin");
  const dialog = page.getByRole("dialog");
  for (const action of ["credit", "disable"]) {
    await console.getByRole("button", { name: "管理", exact: true }).click();
    await dialog.getByLabel("管理操作").selectOption(action);
    if (action === "credit") await dialog.getByLabel("金额").fill("123.45");
    await dialog.getByLabel("操作原因").fill("Browser test " + action);
    await dialog.getByLabel("管理员密码").fill(operator.password);
    await dialog.getByRole("button", { name: "确认操作" }).click();
    await expect(dialog).toHaveCount(0);
    if (action === "credit") await expect(console.locator("table")).toContainText("123.45");
    else await expect(console.locator("table")).toContainText("已停用");
  }
  await openAdminSection(page, "操作审计");
  await expect(console.locator("table")).toContainText("Browser test credit");
  await expect(console.locator("table")).toContainText("Browser test disable");
  await check(page, info, "audit");
  await console.getByLabel("管理员或目标账户").fill(person.email);
  await console.getByLabel("操作类型").selectOption("credit");
  await console.getByRole("button", { name: "筛选", exact: true }).click();
  await expect(console.locator("table")).toContainText("Browser test credit");
  await expect(console.locator("table")).not.toContainText("Browser test disable");
  const exported = page.waitForResponse(r => r.url().includes("/admin/audit.csv"));
  await console.getByRole("button", { name: "导出 CSV" }).click();
  const response = await exported;
  expect(response.ok()).toBeTruthy();
  expect(new URL(response.url()).searchParams.get("q")).toEqual(person.email);
  expect(new URL(response.url()).searchParams.get("action")).toEqual("credit");
  await openAdminSection(page, "运行监控");
  await expect(console.locator(".ops-monitor")).toContainText("运行正常");
  await check(page, info, "monitor");
  expect((await request.post("/api/v1/auth/login", { data: person })).status()).toBe(403);
});
