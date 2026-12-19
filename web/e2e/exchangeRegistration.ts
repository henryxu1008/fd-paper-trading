import { expect, type Page, type Response } from "@playwright/test";

export async function registerForExchange(page: Page, path: "/venues" | "/connections", password: string) {
  await page.goto(path);
  await page.getByRole("link", { name: "去注册" }).click();
  await expect(page).toHaveURL(/\/register$/);
  // BrowserRouter updates the URL before the transition has replaced the
  // login form. Both forms have email and password fields.
  const form = page.locator(".auth-form").filter({
    has: page.getByRole("heading", { name: "注册账户", exact: true }),
  });
  await expect(form).toBeVisible();
  const email = "simulate-" + crypto.randomUUID() + "@example.invalid";
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await expect(form.getByLabel("邮箱", { exact: true })).toHaveValue(email);
  const responses = new Map<string, Response>();
  page.on("response", response => responses.set(new URL(response.url()).pathname, response));
  await form.getByRole("button", { name: "注册", exact: true }).click();
  await expect.poll(() => responses.get("/api/v1/auth/register")?.status()).toBe(201);
  await expect.poll(() => responses.get("/api/v1/auth/login")?.status()).toBe(200);
  await expect(page).toHaveURL(url => url.pathname === path);
  return responses;
}
