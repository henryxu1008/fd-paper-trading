import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("pause and resume two funded strategies as a portfolio and trace the original paper fill", async ({ page }, info) => {
  const operations: string[] = [];
  const orders: string[] = [];
  page.on("request", req => {
    if (req.method() !== "POST") return;
    const path = new URL(req.url()).pathname;
    if (path === "/api/v1/exchange/strategies/portfolio") operations.push(req.postDataJSON().operation);
    if (path === "/api/v1/exchange/orders" || path.startsWith("/api/v1/exchange/venues")) orders.push(path);
  });
  await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/strategies");
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  const dialog = page.getByRole("dialog");
  const rows = page.locator(".copy-row");
  const checkWidth = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);

  for (const [index, symbol] of ["BTCUSDT", "ETHUSDT"].entries()) {
    if (index) await click("策略回测");
    await expect(page.getByRole("button", { name: "启动模拟交易" })).toBeEnabled({ timeout: 12_000 });
    const form = page.locator(".strategy-form");
    await form.getByRole("combobox", { name: /交易对/ }).selectOption(symbol);
    await form.getByLabel("策略模板").selectOption("dca");
    await form.getByLabel(/买入间隔/).fill("6");
    await form.getByLabel(/每次买入/).fill(index ? "0.01" : "0.0005");
    await form.getByLabel(/策略预算/).fill("1000");
    await click("运行回测");
    await click("启动模拟交易");
    await dialog.getByLabel(/同步已有持仓/).check();
    await click("启用并模拟买入");
    await expect(rows).toHaveCount(index + 1);
  }
  const portfolio = page.getByRole("region", { name: "组合调度" });
  await expect(portfolio).toContainText("2,000 USDT");
  await checkWidth();
  for (const [action, status] of [["批量暂停", "已暂停"], ["批量恢复", "运行中"]]) {
    await click(action + " (2)");
    await expect(dialog.getByRole("button", { name: "确认" + action })).toBeDisabled();
    await dialog.getByLabel("全选可操作策略").check();
    await expect(dialog).toContainText("BTCUSDT");
    await expect(dialog).toContainText("ETHUSDT");
    await click("确认" + action);
    await expect(rows.filter({ hasText: status })).toHaveCount(2);
    if (action === "批量暂停") await page.reload();
  }
  expect(operations).toEqual(["pause", "resume"]);
  await rows.filter({ hasText: "BTCUSDT" }).getByRole("link", { name: /策略版本/ }).click();
  await click("查看收益归因");
  const panel = page.getByRole("region", { name: "版本收益归因" });
  await expect(panel.locator(".release-totals").first()).toContainText("v1");
  await checkWidth();
  const fill = panel.getByRole("link", { name: /回查成交/ }).first();
  await expect(fill).toHaveAttribute("href", /^\/orders\?order_id=copy-\d+$/);
  const id = (await fill.getAttribute("href"))!.split("=")[1];
  await fill.click();
  await expect(dialog).toContainText(id);
  await expect(dialog).toContainText(/BTC\/?USDT/);
  // The assistant reads the same current releases. Pick the plans here so
  // both browsers exercise real fill references, not a fabricated response.
  await page.goto("/assistant");
  const panelAnswer = page.locator(".ai-answer");
  await click("账户诊断");
  await expect(panelAnswer).toContainText("价格上涨 5% 时权益变动", { timeout: 15_000 });
  await click("交易行为");
  await expect(panelAnswer).toContainText("最活跃日成交占比");
  await click("指定两条策略");
  await dialog.getByRole("checkbox", { name: /BTCUSDT/ }).check();
  await dialog.getByRole("checkbox", { name: /ETHUSDT/ }).check();
  const submitted = page.waitForRequest(r => r.method() === "POST" && r.url().endsWith("/exchange/assistant"));
  await click("对比选中策略 (2/2)");
  expect((await submitted).postDataJSON().compare_ids).toHaveLength(2);
  const table = panelAnswer.getByRole("table");
  await expect(table).toContainText("BTCUSDT");
  await expect(table).toContainText("ETHUSDT");
  await expect(panelAnswer.getByRole("link", { name: "回查模拟成交" })).toHaveCount(2);
  await checkWidth();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("comparison.png") });
  await panelAnswer.getByRole("link", { name: "回查模拟成交" }).first().click();
  await expect(dialog).toContainText(id);
  expect(orders).toEqual([]);
});
