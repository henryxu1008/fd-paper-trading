import { expect, test, type Page } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

function panel(page: Page) {
  return page.getByRole("region", { name: "账户通知偏好" });
}

test("a second device can look up a receipt and acknowledge a message without resubmission", async ({ page, browser, baseURL }) => {
  const password = crypto.randomUUID();
  const events = await registerForExchange(page, "/register", password);
  const email = events.get("/api/v1/auth/register")!.request().postDataJSON().email;
  const ticket = page.locator("#order");
  const sent = page.waitForResponse(response => response.url().endsWith("/exchange/orders") &&
    response.request().method() === "POST");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.001");
  await ticket.getByRole("button", { name: "模拟买入 BTC" }).click();
  const posted = await sent;
  const { id } = await posted.json();
  const { request_id } = posted.request().postDataJSON();
  await page.goto("/messages");
  await expect(page.locator(".inbox-row.unread")).toHaveCount(1);
  const secondary = await browser.newContext({ baseURL, viewport: { width: 375, height: 812 } });
  try {
    const other = await secondary.newPage();
    const posts: string[] = [];
    other.on("request", request => {
      if (request.method() === "POST" && request.url().includes("/exchange/")) posts.push(new URL(request.url()).pathname);
    });
    await other.goto("/login");
    await other.getByLabel("邮箱", { exact: true }).fill(email);
    await other.getByLabel("密码", { exact: true }).fill(password);
    await other.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
    await expect(other.locator("#order")).toBeVisible();
    await other.goto("/orders");
    await other.getByText("跨设备核对").click();
    await other.getByLabel("原请求编号").fill(request_id);
    await other.getByRole("button", { name: "核对原请求" }).click();
    await expect(other.locator(".command-lookup [role=status]")).toContainText(id);
    expect(posts).toEqual([]);
    await other.goto("/messages");
    await other.getByRole("button", { name: "全部已读" }).click();
    await expect(other.locator(".inbox-row.unread")).toHaveCount(0);
    await page.bringToFront();
    await expect(page.locator(".inbox-row")).toHaveCount(1);
    await expect(page.locator(".inbox-row.unread")).toHaveCount(0, { timeout: 15000 });
    expect(posts).toEqual(["/api/v1/exchange/messages/read"]);
  } finally {
    await secondary.close();
  }
});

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

test("checks an anonymous device receipt and retries a transient notification failure for a new fill", async ({ page }) => {
  // A simulated WebView receipt bridge, independent from Android emulator tests.
  await page.addInitScript(() => {
    const requests: string[] = [];
    Object.assign(window, {
      fdPaperDevice: { postMessage: () => { requests.push("legacy"); } },
      fdPaperDelivery: {
        onmessage: null as ((event: MessageEvent) => void) | null,
        postMessage(data: string) {
          requests.push(data);
          const reply = (requests.length === 1 && location.pathname.includes("/trade/")) ? "retry" : "posted";
          this.onmessage?.(new MessageEvent("message", { data: reply + ":" + data.split(":")[1] }));
        },
      },
      noticeLog: requests,
    });
  });
  const log = () => page.evaluate(() => (window as Window & { noticeLog?: string[] }).noticeLog);
  await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/mobile");
  const panel = page.getByRole("region", { name: "设备通知" });
  await panel.getByRole("button", { name: "发送测试通知" }).click();
  await expect(panel.getByRole("status")).toContainText("已提交给系统");
  expect(await log()).toEqual([expect.stringMatching(/^notify:[a-f0-9]{32}$/)]);
  await page.goto("/trade/BTCUSDT");
  const ticket = page.locator("#order");
  await ticket.getByPlaceholder("0.00", { exact: true }).fill("0.001");
  await ticket.getByRole("button", { name: "模拟买入 BTC" }).click();
  await expect.poll(log, { timeout: 15_000 }).toHaveLength(2);
  const requests = await log();
  expect(requests).toEqual([expect.stringMatching(/^notify:[a-f0-9]{32}$/), expect.stringMatching(/^notify:[a-f0-9]{32}$/)]);
  expect(new Set(requests).size).toBe(2);
  await page.reload();
  await expect(ticket.getByRole("button", { name: "模拟买入 BTC" })).toBeVisible();
  expect(await log()).toEqual([]);
});
