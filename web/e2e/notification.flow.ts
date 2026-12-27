import { expect, test, type Page } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

function panel(page: Page) {
  return page.getByRole("region", { name: "账户通知偏好" });
}

test("sync account alerts without copying local consent or overwriting a concurrent draft", async ({ page, context }) => {
  const password = crypto.randomUUID();
  const events = await registerForExchange(page, "/register", password);
  const email = events.get("/api/v1/auth/register")!.request().postDataJSON().email;
  await page.goto("/mobile");
  const first = panel(page);
  await first.getByLabel("期权").uncheck();

  // Sign in independently. No browser session or device permission is copied.
  const second = await context.newPage();
  try {
    await second.goto("/login");
    await second.getByLabel("邮箱", { exact: true }).fill(email);
    await second.getByLabel("密码", { exact: true }).fill(password);
    await second.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
    await expect(second.locator("#order")).toBeVisible();
    await second.goto("/mobile");
    const other = panel(second);
    await expect(other.getByLabel("期权")).toBeChecked();
    await other.getByLabel("成交").uncheck();
    await other.getByLabel("免打扰时段").check();
    await other.getByLabel("开始时间").fill("22:15");
    await other.getByLabel("结束时间").fill("06:30");
    await other.getByRole("button", { name: "保存通知偏好" }).click();
    await expect(other.getByText("通知偏好已保存")).toBeVisible();
    await page.bringToFront();
    await expect(first.getByRole("alert")).toContainText("其他设备已更改偏好", { timeout: 15000 });
    await first.getByRole("button", { name: "加载最新偏好" }).click();
    await expect(first.getByLabel("期权")).toBeChecked();
    await expect(first.getByLabel("成交")).not.toBeChecked();
    await expect(first.getByLabel("开始时间")).toHaveValue("22:15");
    await expect(first.getByLabel("结束时间")).toHaveValue("06:30");
    await expect(page.getByRole("button", { name: "关闭设备通知" })).toHaveCount(0);
  } finally {
    await second.close();
  }
});
