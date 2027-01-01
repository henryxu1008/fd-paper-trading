import { expect, test, type Page } from "@playwright/test";

async function register(page: Page) {
  await page.getByLabel("邮箱").fill("rewards-" + crypto.randomUUID() + "@example.invalid");
  await page.getByLabel("密码", { exact: true }).fill(crypto.randomUUID());
  await page.locator(".auth-form").getByRole("button", { name: "注册", exact: true }).click();
  await expect(page).toHaveURL(/\/trade\/BTCUSDT/);
  await expect(page.locator("#main-content")).toHaveAttribute("data-streaming", "true");
}

test("register by invitation, compete, claim first fill and reconcile the inviter rebate", async ({ page, context }, info) => {
  const check = async (screen: Page, name: string) => {
    expect(await screen.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
    if (process.env.FD_EXCHANGE_CAPTURE) await screen.screenshot({ path: info.outputPath(name + ".png") });
  };
  await page.goto("/register");
  await register(page);
  await page.goto("/invitations");
  const link = await page.getByLabel("邀请链接").inputValue();
  const code = await page.locator(".invite-code").innerText();
  const friend = await context.newPage();
  await friend.goto(link);
  await expect(friend.getByLabel("邀请码（选填）")).toHaveValue(code);
  await register(friend);
  await friend.goto("/activities");
  await friend.getByRole("button", { name: "报名参赛" }).click();
  await expect(friend.locator(".contest-entry")).toContainText("我的参赛编号");
  await friend.goto("/futures/BTCUSDT");
  await expect(friend.locator("#main-content")).toHaveAttribute("data-streaming", "true");
  const order = friend.locator("#order");
  await order.getByRole("button", { name: "市价单" }).click();
  await order.getByPlaceholder("0.00").fill("0.002");
  await order.getByRole("button", { name: "开多 BTC" }).click();
  const close = friend.locator(".activity").getByRole("button", { name: "平仓", exact: true });
  await close.click();
  await friend.getByRole("dialog").getByRole("button", { name: "确认平仓" }).click();
  await expect(close).toHaveCount(0);
  await friend.goto("/activities");
  await expect(friend.locator(".contest-entry .my-rank")).toHaveText(/#\d+ .*%/);
  await friend.getByRole("button", { name: "领取奖励" }).click();
  await expect(friend.locator(".activities [role=status].up")).toContainText("已存入资金账户 +5");
  await expect(friend.getByRole("button", { name: "已领取" })).toBeDisabled();
  await check(friend, "activities");
  await page.reload();
  const claim = page.getByRole("button", { name: "领取返佣" });
  await expect(claim).toBeEnabled();
  await expect(page.locator(".invite-stats dd").first()).toHaveText("1");
  await check(page, "invitations");
  await claim.click();
  await expect(page.locator(".activities [role=status].up")).toContainText("已存入资金账户");
  await expect(page.locator(".rebate b")).toHaveText("0");
  await expect(claim).toBeDisabled();
  await page.goto("/wallet?tab=history&section=assets");
  await expect(page.locator(".ledger-event").filter({ hasText: "手续费返佣" })).toBeVisible();
});
