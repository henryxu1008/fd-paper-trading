import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";

async function signOut(page: Page) {
  await page.goto("/account");
  const done = page.waitForResponse(r => r.url().endsWith("/security/logout"));
  await page.locator(".account-home").getByRole("button", { name: "退出登录" }).click();
  expect((await done).status()).toBe(204);
}

test("enroll an authenticator, use one-time backups in classic and exchange, and disable", async ({ page }) => {
  const email = "otp-" + crypto.randomUUID() + "@example.invalid";
  const password = crypto.randomUUID();
  await page.goto("/register");
  await page.getByLabel("邮箱").fill(email);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.locator(".auth-form").getByRole("button", { name: "注册" }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await page.goto("/security");
  await page.getByRole("button", { name: "绑定验证器" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("当前密码").fill(password);
  await dialog.getByRole("button", { name: "获取二维码" }).click();
  await expect(dialog.locator(".authenticator-qr")).toBeVisible();
  // Reuse Passlib for the ephemeral test account, with the seed only on stdin.
  const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
  const otp = execFileSync(python, ["-c", "import sys; from passlib.totp import TOTP; print(TOTP(sys.stdin.read()).generate().token)"],
    { cwd: "..", input: await dialog.locator(".setup-key").innerText(), encoding: "utf8" }).trim();
  await dialog.getByLabel("六位动态验证码").fill(otp);
  await dialog.getByRole("button", { name: "确认绑定" }).click();
  const backups = (await dialog.locator(".backup-list").innerText()).split(/\s+/);
  expect(backups.length).toBe(8);
  await dialog.getByRole("button", { name: "我已保存" }).click();
  await expect(page.getByRole("button", { name: "停用验证器" })).toBeVisible();
  await signOut(page);

  await page.goto("/classic/m");
  await expect(page).toHaveURL(/\/classic\/login/);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  const submitClassic = page.getByRole("button", { name: "Log in" });
  await submitClassic.click();
  await page.getByLabel("Authenticator or backup code").fill(backups[0]);
  await submitClassic.click();
  await expect(page).toHaveURL(/\/classic\/m$/);
  await signOut(page);

  await page.goto("/security");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("邮箱").fill(email);
  await page.getByLabel("密码", { exact: true }).fill(password);
  const login = page.locator(".auth-form").getByRole("button", { name: "登录", exact: true });
  await login.click();
  await page.getByLabel("动态验证码或备用码").fill(backups[0]);
  await login.click();
  await expect(page.locator(".auth-form [role=alert]")).toBeVisible();
  await page.getByLabel("动态验证码或备用码").fill(backups[1]);
  await login.click();
  await expect(page).toHaveURL(/\/security$/);
  await expect(page.locator(".authenticator-panel strong")).toHaveText("6");
  await page.getByRole("button", { name: "停用验证器" }).click();
  await dialog.getByLabel("当前密码").fill(password);
  await dialog.getByLabel("动态验证码或备用码").fill(backups[2]);
  await dialog.getByRole("button", { name: "确认停用" }).click();
  await expect(page.getByRole("button", { name: "绑定验证器" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
