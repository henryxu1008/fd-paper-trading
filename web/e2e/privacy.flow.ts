import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { quotes, wallet } from "../src/exchange/fixtures.testdata";

test.use({ serviceWorkers: "block" });

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
}

test("trial privacy links, personal download and irreversible closure", async ({ page }) => {
  const account = wallet.user;
  const password = "trial-example-only";
  const factor = "123456";
  const posts: string[] = [];
  const usage = { used: 1, limit: 2 };
  const archive = JSON.stringify({ user_id: account.id, profile: { email: account.email } }).slice(0, -1) +
    ',"entries":[{"id":9007199254740993}]}';
  let blocked = true;
  await page.routeWebSocket("**/api/v1/exchange/stream**", () => {});
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice("/api/v1".length);
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === "/auth/login") return reply({ access_token: "trial-fixture" });
    if (path === "/auth/trial") return reply({ enabled: true });
    if (path === "/exchange/markets") return reply(quotes);
    if (path === "/exchange/portfolio") return reply(wallet);
    if (path === "/exchange/workspace") return reply({
      id: "trial", owner_id: account.id, plans: usage, orders: { per_second: 10, burst: 20 },
      resources: { streams: usage, compute: usage, exports: usage },
    });
    if (path === "/exchange/community/portal") return reply({
      role: "member", permissions: [], announcements: [], activities: [],
    });
    if (path === "/exchange/security") return reply({
      sessions: [], events: [], recovery_enabled: false, authenticator_enabled: true, backup_count: 2,
    });
    if (path === "/exchange/privacy") return reply({
      user_id: account.id, retention_days: 30, factor_required: true,
      blockers: blocked ? ["active_orders", "active_plans"] : [],
    });
    if (request.method() === "POST" && path.startsWith("/exchange/privacy/")) {
      const action = path.split("/").at(-1)!;
      const body = request.postDataJSON();
      posts.push(action);
      expect(body).toEqual({ current_password: password, factor, ...(action === "close" && { confirm_email: account.email }) });
      if (action === "export") return route.fulfill({
        headers: { "X-Export-Owner": account.id }, contentType: "application/json", body: archive,
      });
      if (action === "close") return route.fulfill({ status: 204 });
    }
    return route.fulfill({ status: 404 });
  });

  await page.goto("/account");
  const login = page.locator(".auth-form");
  await login.getByLabel("邮箱", { exact: true }).fill(account.email);
  await login.getByLabel("密码", { exact: true }).fill(password);
  await login.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("link", { name: "数据与隐私" }).click();
  await expect(page).toHaveURL(/\/security#privacy$/);
  const panel = page.getByRole("region", { name: "数据与隐私" });
  const close = panel.getByRole("button", { name: "注销试用账户" });
  await expect(panel).toContainText("保留 30 天");
  await expect(panel.getByRole("link", { name: "我的跟单" })).toHaveAttribute("href", "/copy-trading?tab=mine");
  await expect(close).toBeDisabled();
  await fits(page);

  await panel.getByRole("button", { name: "导出我的数据" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("当前密码").fill(password);
  await dialog.getByLabel("动态验证码或备用码").fill(factor);
  const downloading = page.waitForEvent("download");
  await dialog.getByRole("button", { name: "下载 JSON 文件" }).click();
  const file = await downloading;
  expect(file.suggestedFilename()).toBe("fd-paper-personal-data.json");
  expect(await readFile(await file.path(), "utf8")).toBe(archive);
  await expect(panel.getByRole("status")).toContainText("已请求下载");
  blocked = false;
  await panel.getByRole("button", { name: "刷新注销条件" }).click();
  await close.click();
  await expect(dialog).toContainText("账户无法恢复");
  await dialog.getByRole("button", { name: "取消" }).click();
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual(["export"]);

  await close.click();
  await dialog.getByRole("button", { name: "继续验证身份" }).click();
  await fits(page);
  await dialog.getByLabel("重新输入账户邮箱").fill(account.email);
  await dialog.getByLabel("当前密码").fill(password);
  await dialog.getByLabel("动态验证码或备用码").fill(factor);
  await dialog.getByRole("button", { name: "确认永久注销" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(login.getByRole("status")).toContainText("试用账户已注销");
  await expect(login.getByLabel("邮箱", { exact: true })).toHaveValue("");
  expect(posts).toEqual(["export", "close"]);
  expect(await page.evaluate(() => sessionStorage.getItem("fd-paper-trading-auth"))).not.toContain("trial-fixture");
  await page.reload();
  await expect(login).toBeVisible();
});
