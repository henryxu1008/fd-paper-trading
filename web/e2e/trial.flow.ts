import { expect, test, type Page } from "@playwright/test";
import { quotes, wallet } from "../src/exchange/fixtures.testdata";

// Exercise the production UI with an isolated, synthetic trial. Never send
// credentials to the normal practice server or require a real mailbox.
test.use({ serviceWorkers: "block" });
const email = "trial@example.com", adminEmail = "staff@example.com";
const password = "trial-password-example", code = "abc012de".repeat(4);
const invitations = "/exchange/admin/trial/invitations";

async function mockTrial(page: Page, admin = false) {
  const posts: string[] = [];
  let status: "pending" | "revoked" | undefined;
  await page.routeWebSocket("**/api/v1/exchange/stream**", () => {});
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice("/api/v1".length);
    if (request.method() === "POST") {
      posts.push(path);
      if (path === "/auth/register") return route.fulfill({ status: 201, json: {} });
      if (path === "/auth/login") return route.fulfill({ json: { access_token: "testing-only" } });
      if (path === "/auth/trial/request-reset") return route.fulfill({ status: 202, json: null });
      if (path === "/auth/trial/reset") return route.fulfill({ status: 204 });
      if (path === invitations) {
        status = "pending";
        return route.fulfill({ status: 201, json: {} });
      }
      if (path === invitations + "/example/revoke") {
        status = "revoked";
        return route.fulfill({ status: 204 });
      }
    } else {
      if (path === "/auth/trial") return route.fulfill({ json: { enabled: true } });
      if (path === "/exchange/markets") return route.fulfill({ json: quotes });
      if (path === "/exchange/portfolio") return route.fulfill({ json: {
        ...wallet, user: { ...wallet.user, email: admin ? adminEmail : email, is_admin: admin },
      } });
      if (path === "/exchange/community/portal") return route.fulfill({ json: {
        role: admin ? "admin" : "member", permissions: admin ? ["users"] : [], announcements: [], activities: [],
      } });
      if (path === "/exchange/admin/users") return route.fulfill({ json: { users: [], total: 0, active: 0, next: null } });
      if (path === invitations) return route.fulfill({ json: {
        items: status ? [{ id: "example", email, status, created_at: 1, expires_at: 86401 }] : [],
        limit: 2, pending: status === "pending" ? 1 : 0, registered: 1,
      } });
    }
    return route.fulfill({ status: 404 });
  });
  return posts;
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
}

test("trial visitors recover by email and register using only the invitation from their inbox", async ({ page }) => {
  const posts = await mockTrial(page);
  await page.goto("/recover");
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByRole("button", { name: "发送重置码" }).click();
  await expect(form.getByRole("status")).toContainText("15 分钟");
  await form.getByLabel("邮箱重置码").fill(code);
  await form.getByLabel("新密码", { exact: true }).fill(password);
  await form.getByLabel("确认新密码").fill(password);
  await fits(page);
  await form.getByRole("button", { name: "重置密码" }).click();
  await expect(form).toContainText("密码已重置");
  expect(posts).toEqual(["/auth/trial/request-reset", "/auth/trial/reset"]);
  await page.goto("/account");
  await form.getByRole("link", { name: "受邀注册" }).click();
  await expect(form.getByLabel("邮箱邀请码")).toHaveValue("");
  await expect(form).toContainText("仅模拟交易");
  await fits(page);
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("邮箱邀请码").fill(code);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "注册", exact: true }).click();
  await expect(page.locator(".profile")).toContainText("客户试用");
  expect(posts.slice(2)).toEqual(["/auth/register", "/auth/login"]);
  for (const href of ["/venues", "/connections", "/invitations", "/developer", "/classic/"]) {
    await expect(page.locator('a[href="' + href + '"]')).toHaveCount(0);
    await page.goto(href);
    await expect(page).toHaveURL(url => url.pathname === "/");
  }
});

test("trial administrators confirm invitations and see refreshed status after revocation", async ({ page }) => {
  const posts = await mockTrial(page, true);
  await page.goto("/admin");
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(adminEmail);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "登录", exact: true }).click();
  const panel = page.getByRole("region", { name: "客户试用邀请" });
  await panel.getByRole("button", { name: "邀请客户" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("邮箱", { exact: true }).fill(email);
  await dialog.getByLabel("管理员密码").fill(password);
  await dialog.getByRole("button", { name: "发送邀请" }).click();
  await expect(panel).toContainText("邀请已提交");
  await panel.locator("summary").click();
  await expect(panel.getByText(email)).toBeVisible();
  await fits(page);
  await panel.getByRole("button", { name: "撤销邀请" }).click();
  await dialog.getByLabel("管理员密码").fill(password);
  await dialog.getByRole("button", { name: "撤销邀请" }).click();
  await expect(panel.getByText("已撤销", { exact: true })).toBeVisible();
  expect(posts).toEqual(["/auth/login", invitations, invitations + "/example/revoke"]);
});
