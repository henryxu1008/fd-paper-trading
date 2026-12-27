import { expect, type Page, type Response } from "@playwright/test";

export async function registerForExchange(page: Page, path: "/venues" | "/connections" | "/register", password: string) {
  await page.goto(path);
  if (path !== "/register") await page.getByRole("link", { name: "去注册" }).click();
  return completeRegistration(page, password, path === "/register" ? "/trade/BTCUSDT" : path);
}

export async function completeRegistration(page: Page, password: string, destination: string) {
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
  // Observe each request within Auth's own timeout. A cold start can spend
  // most of a navigation assertion's timeout before login even begins.
  for (const [route, status] of [["/api/v1/auth/register", 201], ["/api/v1/auth/login", 200]] as const) {
    await expect.poll(() => responses.has(route), { timeout: 12_000, message: route }).toBe(true);
    expect(responses.get(route)?.status(), route).toBe(status);
  }
  await expect(page).toHaveURL(url => url.pathname === destination);
  if (destination === "/trade/BTCUSDT") {
    // The terminal starts a second request after loading the wallet. Do not
    // tear down the document while WebKit is receiving the account rules.
    const rules = "/api/v1/exchange/discipline";
    await expect.poll(() => responses.has(rules), { timeout: 12_000, message: rules }).toBe(true);
    const response = responses.get(rules)!;
    expect(response.status(), rules).toBe(200);
    expect(await response.finished(), rules).toBeNull();
  }
  return responses;
}
