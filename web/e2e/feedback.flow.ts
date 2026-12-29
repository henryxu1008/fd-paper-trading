import { expect, test, type Page } from "@playwright/test";
import { quotes, wallet } from "../src/exchange/fixtures.testdata";

// The trial deployment itself is exercised with PostgreSQL and Django in the
// container rehearsal. This isolates viewport and role transitions per tab.
test.use({ serviceWorkers: "block" });
const support = "/exchange/support";
const question = "试用账户怎样找到第一笔订单？";
const answer = "打开订单中心就可以看到成交记录。";
const ticket = {
  id: 9, title: "试用订单", state: "open", category: "onboarding", assigned: false, mine: false,
  created: 10, updated: 11, due_at: 86410, first_response_at: null, resolved_at: null, closed_at: null,
  rating: null, overdue: false, more: false,
};

async function open(page: Page, staff: boolean) {
  const posts: { action?: string; category?: string; text?: string; rating?: number }[] = [];
  const rows = [{ id: 1, text: question, staff: false, time: 10, kind: "message" }];
  await page.routeWebSocket("**/api/v1/exchange/stream**", () => {});
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.slice("/api/v1".length);
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === "/auth/login") return reply({ access_token: "testing-only" });
    if (path === "/auth/trial") return reply({ enabled: true });
    if (path === "/exchange/markets") return reply(quotes);
    if (path === "/exchange/portfolio") return reply(wallet);
    if (path === "/exchange/community/portal") return reply({
      role: staff ? "support" : "member", permissions: staff ? ["support"] : [], announcements: [], activities: [],
    });
    if (path === support || path === support + "/9") {
      if (request.method() === "POST") {
        const { action, category, text, rating } = request.postDataJSON();
        posts.push({ action, category, text, rating });
        if (!action || action === "resolve") rows.push({ id: 2, text: answer, staff: true, time: 19, kind: "resolve" });
        if (action === "followup" || action === "rate") rows.push({
          id: 3, text, staff, time: 29, kind: action === "rate" ? "rating" : action, ...rating && { rating },
        });
      }
      const claimed = posts.length > 0;
      const resolved = rows.length > 1;
      const closed = rows.some(row => row.kind === "rating");
      const detail = { ...ticket, title: claimed ? ticket.title : "", assigned: claimed, mine: staff && claimed,
        ...staff && { batch: "cohort-1" },
        ...resolved && { state: "resolved", first_response_at: 19, resolved_at: 19 },
        ...closed && { state: "closed", rating: 5, closed_at: 29 },
      };
      if (request.method() === "GET" && path === support) {
        return reply({ items: staff || claimed ? [detail] : [], more: false, batches: ["cohort-1"] });
      }
      return reply({ ...detail, messages: rows.filter(row => row.id > Number(url.searchParams.get("after"))) });
    }
    return route.fulfill({ status: 404 });
  });
  await page.goto("/support?" + (staff ? "staff=1" : "feedback=1"));
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill("demo@example.com");
  await form.getByLabel("密码", { exact: true }).fill("trial-demo-123");
  await form.getByRole("button", { name: "登录", exact: true }).click();
  return posts;
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
}

test("trial feedback opens from the guide, receives help and closes with a rating", async ({ page }) => {
  const posts = await open(page, false);
  await page.getByLabel("问题分类").selectOption("onboarding");
  await page.getByLabel("工单标题").fill(ticket.title);
  await page.getByLabel("问题描述").fill(question);
  await fits(page);
  await page.getByRole("button", { name: "提交工单" }).click();
  await expect(page.getByRole("log")).toContainText(answer);
  await expect(page).toHaveURL(/\/support\?ticket=9$/);
  await page.reload();
  await expect(page.locator(".feedback-timeline")).toContainText("首次回复");
  await page.getByRole("combobox", { name: "评分", exact: true }).selectOption("5");
  await page.getByLabel("评价留言（选填）").fill("谢谢");
  await page.getByRole("button", { name: "评价并关闭" }).click();
  await expect(page.locator(".desk-subject")).toContainText("已关闭");
  await expect(page.getByRole("log")).toContainText("谢谢");
  await fits(page);
  expect(posts).toMatchObject([{ category: "onboarding", text: question }, { action: "rate", rating: 5 }]);
});

test("a delegated agent can claim, resolve and follow up without administrator controls", async ({ page }) => {
  const posts = await open(page, true);
  await page.getByLabel("试用批次").selectOption("cohort-1");
  await page.getByRole("button", { name: /接单并查看/ }).click();
  await expect(page.getByRole("log")).toContainText(question);
  await expect(page.getByLabel("选择客服")).toHaveCount(0);
  await page.getByLabel("回复内容").fill(answer);
  await page.getByRole("button", { name: "回复并解决" }).click();
  await expect(page.getByRole("log")).toContainText(answer);
  await page.getByLabel("回复内容").fill("找到订单了吗？");
  await page.getByRole("button", { name: "发送回访" }).click();
  await expect(page.getByRole("log")).toContainText("找到订单了吗？");
  await fits(page);
  expect(posts.map(post => post.action)).toEqual(["assign", "resolve", "followup"]);
});
