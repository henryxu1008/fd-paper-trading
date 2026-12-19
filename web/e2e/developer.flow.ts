import { expect, test } from "@playwright/test";

// Neither the one-time secret view nor its response belongs in failure artifacts.
test.use({ trace: "off", screenshot: "off", video: "off" });

test("create a read key, enforce its scope, revoke it and manage a local webhook", async ({ page }, info) => {
  const password = crypto.randomUUID();
  await page.goto("/register");
  await page.getByLabel("邮箱", { exact: true }).fill("dev-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await page.goto("/developer");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const confirm = async () => {
    await dialog.getByLabel("当前密码").fill(password);
    await dialog.getByRole("button", { name: "确认操作" }).click();
  };
  const saved = async () => {
    await dialog.getByRole("button", { name: "已安全保存" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.locator("textarea[readonly]")).toHaveCount(0);
  };

  await button("创建密钥").click();
  await dialog.getByLabel("密钥名称").fill("Portfolio monitor");
  await confirm();
  const key = await dialog.locator("textarea[readonly]").inputValue();
  await saved();
  await expect(page.getByText("Portfolio monitor", { exact: true })).toBeVisible();

  // Restrict failure messages to the HTTP status. Transport errors can include request headers.
  const call = async (path: string, data?: object) => {
    try {
      return await page.request.fetch("/api/v1/exchange/developer/" + path, {
        method: data ? "POST" : "GET", data, maxRedirects: 0, headers: { Authorization: "Bearer " + key },
      });
    } catch {
      throw new Error("Could not reach the practice developer API");
    }
  };
  expect((await call("portfolio")).status()).toBe(200);
  const quote = await call("markets?symbol=BTCUSDT&limit=1");
  expect(quote.status()).toBe(200);
  const denied = await call("orders", {
    request_id: crypto.randomUUID(), quoted_at: (await quote.json()).time,
    product: "spot", side: "BUY", symbol: "BTCUSDT", quantity: "0.001",
  });
  expect(denied.status()).toBe(403);
  await button("撤销密钥").click();
  await confirm();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("已撤销", { exact: true })).toBeVisible();
  expect((await call("portfolio")).status()).toBe(401);

  await button("启用 Webhook").click();
  await confirm();
  await saved();
  await expect(button("停用 Webhook")).toBeVisible();
  await page.reload();
  await expect(button("停用 Webhook")).toBeVisible();
  await expect(page.locator("textarea[readonly]")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("developer.png"), fullPage: true });
  await button("停用 Webhook").click();
  await confirm();
  await expect(dialog).toHaveCount(0);
  await expect(button("启用 Webhook")).toBeEnabled();
});
