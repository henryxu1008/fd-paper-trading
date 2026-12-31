import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import { liveFixture, portfolioFixture } from "./venueFixture";
import type { Overview, RiskCaps } from "../src/exchange/venueModel";

test.use({ serviceWorkers: "block" });

test("backtest an edit, shadow and replay a closed bar, then promote and roll back a personal strategy", async ({ page }, info) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  const exchange: string[] = [];
  await page.context().route(url => url.pathname.startsWith("/api/v1/exchange/venues"), route => {
    exchange.push(route.request().method());
    return route.abort();
  });
  const password = crypto.randomUUID();
  await registerForExchange(page, "/register", password);
  await expect(page.locator("#order")).toBeVisible();
  await page.goto("/strategies");
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  const start = page.getByRole("button", { name: "启动交易练习" });
  await expect(start).toBeEnabled({ timeout: 12000 });
  await page.getByLabel("策略模板").selectOption("dca");
  await page.getByLabel(/买入间隔/).fill("1");
  await page.getByLabel(/每次买入/).fill("0.0005");
  await page.getByLabel(/策略预算/).fill("1000");
  await click("运行回测");
  await start.click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel(/同步已有持仓/).check();
  await dialog.getByRole("button", { name: "启用并练习买入" }).click();
  await page.locator(".copy-row").getByRole("link", { name: /策略版本/ }).click();
  await click("新建版本");
  await expect(page.getByLabel(/策略预算/)).toBeDisabled();
  await page.getByLabel(/每次买入/).fill("0.001");
  const save = page.getByRole("button", { name: "保存候选版本" });
  await expect(save).toBeDisabled();
  await click("运行回测");
  await save.click();
  await click("开始影子运行");
  await expect(dialog.getByLabel("当前密码")).toHaveCount(0);
  await click("确认 · 开始影子运行");
  const shadow = page.locator(".signal-observation").filter({ hasText: "影子运行 · v2" });
  await expect(shadow).toContainText("收盘至首次决策");
  await expect(shadow).toContainText("影子相对练习滑点");
  await expect(shadow).toContainText("影子量 − 练习量");
  await shadow.getByRole("button", { name: "复算信号" }).click();
  await expect(shadow).toContainText("复算一致");
  await page.getByText("执行诊断").click();
  const evidence = page.locator(".execution-evidence");
  await expect(evidence).toContainText("影子运行 v2");
  await expect(evidence.getByRole("link", { name: /查看练习订单/ }).first()).toHaveAttribute("href", /environment=paper&q=copy-\d+$/);
  const width = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(info.project.use.viewport!.width);
  await width();
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("versions.png"), fullPage: true });
  for (const [operation, version] of [["升级练习策略", "v2"], ["回退练习策略", "v1"]]) {
    await click(operation);
    await expect(dialog).toContainText("关联的外部自动计划");
    await dialog.getByLabel("当前密码").fill(password);
    await click("确认 · " + operation);
    await expect(page.locator(".strategy-release").filter({ hasText: "当前练习版本" })).toContainText(version);
    await expect(page.getByRole("button", { name: "结束影子运行" })).toHaveCount(0);
    await width();
  }
  await page.reload();
  await expect(page.locator(".strategy-release").filter({ hasText: "当前练习版本" })).toContainText("v1");
  await expect(shadow).toHaveCount(1);
  await click("我的策略 (1)");
  await click("结束策略");
  await click("确认结束策略");
  await expect(page.locator(".copy-row")).toHaveCount(0, { timeout: 12000 });
  await click("策略版本");
  await expect(page.getByLabel("选择个人策略")).toBeVisible();
  await expect(page.locator(".strategy-release").filter({ hasText: "结束时版本" })).toContainText("v1");
  await page.reload();
  await expect(page.locator(".strategy-versions")).toContainText("策略已结束");
  await expect(page.getByRole("button", { name: /新建版本|影子运行|升级练习策略|回退练习策略/ })).toHaveCount(0);
  await shadow.getByRole("button", { name: "复算信号" }).click();
  await expect(shadow).toContainText("复算一致");
  // Analysis must explain the archived funded version, not its former shadow.
  const strategy = await page.getByLabel("选择个人策略").inputValue();
  await page.getByRole("link", { name: "请助手解释策略" }).click();
  await expect(page.locator(".ai-selected code")).toHaveText(strategy);
  await click("提问");
  const card = page.locator(".ai-records > ol > li");
  await expect(card).toHaveCount(1, { timeout: 20000 });
  await expect(card).toContainText("定期买入 · 4h · v1");
  await expect(card).toContainText("已结束");
  await expect(card).toContainText(strategy);
  // Decisions belong to the funded record, including after archival.
  const decisions = card.locator(".execution-evidence ol > li");
  await expect(decisions.first()).toBeAttached();
  await expect(decisions.filter({ hasText: "影子" })).toHaveCount(0);
  await width();
  await card.getByRole("link", { name: "查看策略版本" }).click();
  await expect(page.getByLabel("选择个人策略")).toHaveValue(strategy);
  // The original purchase remains independently reviewable after archival.
  await page.getByText("执行诊断").click();
  const paper = evidence.getByRole("link", { name: /查看练习订单/ }).last();
  const reference = (await paper.getAttribute("href"))!.split("q=")[1];
  await paper.click();
  await expect(page.locator(".oc-row")).toHaveCount(1);
  await page.locator(".oc-row").click();
  const detail = page.locator(".oc-detail");
  await expect(detail).toContainText(reference);
  await detail.getByText("执行诊断").click();
  await expect(detail.locator(".execution-evidence")).toContainText("交易信号");
  await expect(detail.locator(".execution-evidence")).toContainText("计划编号");
  await width();
  expect(exchange).toEqual([]);
  expect(errors).toEqual([]);
});

test("review a portfolio policy separately from the selected account using a browser-only fixture", async ({ page }, info) => {
  const password = crypto.randomUUID(), base = "/api/v1/exchange/venues";
  let fixture: Overview | undefined;
  const commands: string[] = [];
  const limits: RiskCaps = { max_gross: "3000", max_pending: "500", max_orders: 5, max_daily: "900",
    max_auto: "400", max_drawdown_pct: "15.75" };
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(base.length);
    if (req.method() === "GET" && !path) return fixture ? route.fulfill({ json: fixture }) : route.continue();
    commands.push(path);
    if (path !== "/risk" || req.method() !== "POST" || !fixture?.risk) return route.abort();
    const { current_password, ...payload } = req.postDataJSON();
    if (current_password !== password) return route.abort();
    expect(payload).toEqual({ action: "configure", review_id: fixture.risk.review_id, limits });
    fixture.risk.limits = limits;
    fixture.accounts[0].armed = false;
    fixture.accounts[0].writable = false;
    return route.fulfill({ json: { ok: true } });
  });
  const responses = await registerForExchange(page, "/venues", password);
  await expect.poll(() => responses.get(base)?.status()).toBe(200);
  await expect(page.locator(".live-page")).toContainText("还没有连接实盘账户");
  const account = { ...liveFixture(), total_usdt: "1816.5", max_daily: "1000" };
  fixture = { ...await responses.get(base)!.json(), accounts: [account], total_usdt: account.total_usdt,
    risk: portfolioFixture(account, { peak: "1816.5", daily: "160", spot: "1000", swaps: "300", pending: "80",
      orders: 1, gross: "1380", auto: "30", allocated: "70", manual_room: "420", symbols: { ETH: "1380" } }) };
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  await click("刷新");
  await click("组合风控");
  await click("设置组合限额");
  const dialog = page.getByRole("dialog");
  const confirm = dialog.getByRole("button", { name: "核对后确认" });
  for (const [label, value] of [["总敞口上限", "3000"], ["未结金额上限", "500"], ["未结订单数上限", "5"],
    ["每日委托总额上限", "900"], ["自动计划每日共享额度", "901"], ["回撤熔断阈值", "15.75"]]) {
    await dialog.getByLabel(new RegExp(label)).fill(value);
  }
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/自动计划每日共享额度/).fill("400");
  await dialog.getByLabel("当前密码").fill(password);
  await confirm.click();
  await expect(page.locator(".portfolio-risk")).toContainText("15.75%");
  account.max_daily = "160";
  Object.assign(fixture.risk!, { capacity: "160", manual_room: "0",
    effective_limits: { max_daily: "160", max_auto: "160", max_pending: "500" } });
  await click("刷新");
  const usage = page.locator(".risk-usage");
  await expect(usage.filter({ hasText: "今日累计委托" })).toContainText("160 / 160");
  await expect(usage.filter({ hasText: "今日累计委托" })).toContainText("配置上限 · 900 USDT");
  await expect(usage.filter({ hasText: "自动计划今日已用" })).toContainText("30 / 160");
  await expect(usage.filter({ hasText: "自动计划今日已用" })).toContainText("配置上限 · 400 USDT");
  expect(commands).toEqual(["/risk"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("portfolio.png"), fullPage: true });
});
