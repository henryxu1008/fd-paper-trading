import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";

function account() {
  return { email: "social-" + crypto.randomUUID() + "@example.invalid", password: crypto.randomUUID() };
}

async function signIn(page: Page, identity: ReturnType<typeof account>) {
  await page.goto("/login");
  await page.getByLabel("邮箱").fill(identity.email);
  await page.getByLabel("密码", { exact: true }).fill(identity.password);
  await page.locator(".auth-form").getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.locator("#order")).toBeVisible({ timeout: 12000 });
}

test("publish a strategy post, bookmark, comment and resolve a report", async ({ page, request, context }, info) => {
  test.setTimeout(90000);
  const owner = account(), viewer = account(), admin = account(), reviewer = account();
  for (const data of [owner, viewer, admin, reviewer]) {
    expect((await request.post("/api/v1/auth/register", { data })).status()).toBe(201);
  }
  const python = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
  for (const { email } of [admin, reviewer]) {
    execFileSync(python, ["-m", "fd_paper_trading.paper_exchange.admin_cli", "--grant", "--email", email],
      { cwd: "..", env: { ...process.env, PAPER_DATABASE_URL: process.env.FD_EXCHANGE_TEST_URL } });
  }

  // The ordinary strategy API provisions exactly one public signal. Only the
  // owner's explicit form confirmation may attach it to their community name.
  const token = (await (await request.post("/api/v1/auth/login", { data: owner })).json()).access_token;
  const headers = { Authorization: "Bearer " + token };
  const base = "/api/v1/exchange";
  const quoted_at = (await (await request.get(base + "/portfolio", { headers })).json()).time;
  const start = await request.post(base + "/strategies", { headers, data: {
    request_id: crypto.randomUUID(), quoted_at, symbol: "BTCUSDT", template: "dca", budget: "1000",
    params: { quantity: 0.001, interval_bars: 6 },
  } });
  expect(start.ok()).toBe(true);
  const alias = "Demo_" + crypto.randomUUID().slice(0, 8);
  const publish = await request.post(base + "/strategies/" + (await start.json()).id + "/publish", {
    headers, data: { alias, share_performance: false, request_id: crypto.randomUUID() },
  });
  expect(publish.ok()).toBe(true);

  const errors: Error[] = [];
  const post = "按日分批买入的模拟记录 " + alias;
  const comment = "如何调整间隔？";
  const fit = async (p: Page, name: string) => {
    expect(await p.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
    if (process.env.FD_EXCHANGE_CAPTURE) await p.screenshot({ path: info.outputPath(name + ".png") });
  };
  page.on("pageerror", e => errors.push(e));
  await signIn(page, owner);
  await page.goto("/strategies?tab=mine");
  await page.getByRole("link", { name: "分享策略 · " + alias }).click();
  const modal = page.getByRole("dialog");
  await expect(modal.getByRole("combobox")).toHaveValue((await publish.json()).execution.publication_id);
  await modal.getByLabel("动态内容").fill(post);
  const submit = modal.getByRole("button", { name: "发布动态" });
  await expect(submit).toBeDisabled();
  await modal.getByRole("checkbox").check();
  await submit.click();
  // The public feed can still contain other projects' posts while publication
  // transitions to the current member's feed.
  await expect(page.locator(".social-post").filter({ hasText: post })).toHaveCount(1);
  await expect(page.locator(".social-center")).not.toContainText(owner.email);
  await fit(page, "my-posts");

  const other = await context.newPage();
  other.on("pageerror", e => errors.push(e));
  await signIn(other, viewer);
  await other.goto("/social");
  const card = other.locator(".social-post").filter({ hasText: post });
  await card.getByRole("button", { name: "收藏", exact: true }).click();
  await expect(card.getByRole("button", { name: "已收藏" })).toBeVisible();
  await other.getByRole("button", { name: "我的收藏" }).click();
  await card.locator(".social-byline a").click();
  await expect(other.locator(".social-profile")).toContainText(alias);
  await expect(other.locator(".social-profile")).toContainText("未公开绩效");
  await expect(other.locator(".social-profile")).not.toContainText(owner.email);
  await fit(other, "profile");
  await card.getByRole("button", { name: /评论 0/ }).click();
  await card.getByRole("button", { name: "写评论" }).click();
  const dialog = other.getByRole("dialog");
  await dialog.getByLabel("评论内容").fill(comment);
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "发布评论" }).click();
  await expect(card.locator(".social-thread")).toContainText(comment);
  await card.getByRole("button", { name: "举报", exact: true }).click();
  await dialog.getByLabel("举报原因").fill("请核实该策略的说明");
  await dialog.getByRole("button", { name: "确认 · 举报内容" }).click();
  await expect(card.getByRole("button", { name: "已举报" })).toBeDisabled();

  const moderator = await context.newPage();
  moderator.on("pageerror", e => errors.push(e));
  await signIn(moderator, admin);
  await moderator.goto("/social?tab=reports");
  const report = moderator.locator(".social-report").filter({ hasText: post });
  await report.getByRole("button", { name: "隐藏内容" }).click();
  const confirm = moderator.getByRole("dialog");
  await confirm.getByRole("combobox").selectOption("misleading");
  await confirm.getByLabel("处理原因").fill("已核实说明不完整");
  await confirm.getByLabel("管理员密码").fill(admin.password);
  await confirm.getByRole("button", { name: "确认 · 隐藏内容" }).click();
  await expect(confirm).toHaveCount(0);
  await moderator.getByRole("button", { name: "已处理", exact: true }).click();
  await expect(report).toContainText("已隐藏");
  await fit(moderator, "reviewed");
  await other.goto("/social?tab=saved");
  await expect(other.getByText("暂无收藏")).toBeVisible();
  await expect(card).toHaveCount(0);
  await page.goto("/social?tab=cases");
  const restriction = page.locator(".social-report").filter({ hasText: post });
  await expect(restriction).toContainText("误导性陈述");
  await expect(restriction).not.toContainText("已核实说明不完整");
  await restriction.getByRole("button", { name: "提交申诉" }).click();
  await modal.getByLabel("申诉理由").fill("模拟记录中已标注区间");
  await modal.getByRole("button", { name: "确认 · 提交申诉" }).click();
  await expect(restriction).toContainText("申诉待复核");
  await moderator.getByRole("button", { name: "申诉复核" }).click();
  await expect(report).toContainText("请由另一位审核员处理");
  await moderator.close();

  const independent = await context.newPage();
  independent.on("pageerror", e => errors.push(e));
  await signIn(independent, reviewer);
  await independent.goto("/social?tab=appeals");
  const appeal = independent.locator(".social-report").filter({ hasText: post });
  await expect(appeal).toContainText("模拟记录中已标注区间");
  await fit(independent, "appeal");
  await appeal.getByRole("button", { name: "解除隐藏" }).click();
  const decision = independent.getByRole("dialog");
  await decision.getByLabel("复核答复").fill("已核对模拟记录");
  await decision.getByLabel("管理员密码").fill(reviewer.password);
  await decision.getByRole("button", { name: "确认 · 解除隐藏" }).click();
  await expect(decision).toHaveCount(0);
  await page.reload();
  await expect(restriction).toContainText("已核对模拟记录");
  await other.reload();
  await expect(card).toBeVisible();
  await expect(card).not.toContainText("模拟记录中已标注区间");
  await other.close();
  await independent.close();
  expect(errors).toEqual([]);
});
