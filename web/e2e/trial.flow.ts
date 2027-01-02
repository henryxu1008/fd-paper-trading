import { expect, test, type Page } from "@playwright/test";
import { btc, quotes, wallet } from "../src/exchange/fixtures.testdata";
import type { Market } from "../src/exchange/types";

// Exercise the production UI with an isolated, synthetic trial. Never send
// credentials to the normal practice server or require a real mailbox.
test.use({ serviceWorkers: "block" });
const email = "trial@example.com", adminEmail = "staff@example.com";
const password = "trial-password-example", code = "abc012de".repeat(4);
const invitations = "/exchange/admin/trial/invitations";

async function mockTrial(page: Page, admin = false, local = false, publicSignup = false) {
  const posts: string[] = [];
  let ordered = false;
  let batch = "default";
  let status: "pending" | "revoked" | undefined;
  await page.routeWebSocket("**/api/v1/exchange/stream**", () => {});
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice("/api/v1".length);
    if (request.method() === "POST") {
      posts.push(path);
      if (path === "/auth/register") return route.fulfill({ status: 201, json: {} });
      if (path === "/auth/login") return route.fulfill({ json: { access_token: "testing-only" } });
      if (path === "/auth/trial/request-reset") return route.fulfill({ status: 202, json: null });
      if (path === "/auth/trial/reset") return route.fulfill({ status: 204 });
      if (path === "/exchange/orders") {
        ordered = true;
        return route.fulfill({ json: { event: "BUY", id: "trial-order", replayed: false, sequence: 2 } });
      }
      if (path === invitations) {
        status = "pending";
        batch = request.postDataJSON().batch ?? "default";
        return route.fulfill({ status: 201, json: {} });
      }
      if (path === invitations + "/manual") {
        const body = request.postDataJSON();
        if (body.count !== 2 || body.initial_usdt !== 12345 || body.valid_days !== 14 || body.current_password !== password)
          return route.fulfill({ status: 422 });
        return route.fulfill({ status: 201, json: { items: [code, "cd".repeat(16)].map((value, i) => ({
          code: value, id: "manual-" + i, email: null, status: "pending", batch: "default",
          delivery: "manual", initial_usdt: body.initial_usdt, expires_at: 1710000000,
        })) } });
      }
      if (path === invitations + "/example/revoke") {
        status = "revoked";
        return route.fulfill({ status: 204 });
      }
    } else {
      if (path === "/auth/trial") return route.fulfill({ json: {
        enabled: true, ...(publicSignup ? { public_signup: true } : {}),
      } });
      if (path === "/exchange/markets") return route.fulfill({ json: quotes });
      if (path === "/exchange/trial/progress") return route.fulfill({ json: {
        verified_at: quotes.time - 90, login_at: quotes.time - 80, funded_at: quotes.time - 75,
        first_order_at: ordered ? quotes.time : null, grant: quotes.rules.grant, currency: wallet.currency,
      } });
      if (path === "/exchange/mobile/quick") return route.fulfill({ json: {
        owner: wallet.user.id, revision: 0, amounts: ["50", "100", "250"], symbols: [],
      } });
      if (path === "/exchange/discipline") return route.fulfill({ json: {
        now: quotes.time, day_end: quotes.time + 3600, blocked: [],
      } });
      if (path === "/exchange/portfolio") return route.fulfill({ json: {
        ...wallet, sequence: ordered ? 2 : 1,
        user: { ...wallet.user, email: admin ? adminEmail : email, is_admin: admin },
      } });
      if (path === "/exchange/community/portal") return route.fulfill({ json: {
        role: admin ? "admin" : "member", permissions: admin ? ["users"] : [], announcements: [], activities: [],
      } });
      if (path === "/exchange/admin/users") return route.fulfill({ json: { users: [], total: 0, active: 0, next: null } });
      if (path === invitations) return route.fulfill({ json: {
        items: status ? [{ id: "example", email, status, batch, created_at: 1, expires_at: 86401 }] : [],
        batches: status ? [{ batch, invited: 1, pending: status === "pending" ? 1 : 0,
          verified: 0, logged_in: 0, funded: 0, first_order: 0 }] : [],
        email_delivery: !local, limit: local ? 30 : 2, pending: status === "pending" ? 1 : 0, registered: 1,
      } });
    }
    return route.fulfill({ status: 404 });
  });
  return posts;
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
}

test("public trial quotes keep provider times, contract prices and paper execution distinct", async ({ page }, info) => {
  const posts = await mockTrial(page, false, true, true);
  const coin: Market = { ...btc, quality: "ok", source: "binance_spot", age_seconds: 1 };
  const gold: Market = { ...coin, base: "XAU", quote: "USD", symbol: "XAUUSD", name: "Gold", name_zh: "黄金",
    category: "commodities", reference: "xyz:GOLD", source: "hyperliquid_xyz", high: null, low: null, volume: null,
    change: "15", change_pct: 0.03, statistics: { status: "ready", through: quotes.time, interval: "15m", count: 96, expected: 96 } };
  const fx: Market = { ...gold, base: "AUD", symbol: "AUDUSD", category: "forex", reference: "AUD/USD",
    source: "gtrade_fx", name: "Australian dollar", name_zh: "澳元", change: null, change_pct: null,
    statistics: { status: "gap", through: quotes.time, interval: "15m", count: 95, expected: 96 } };
  const pending: Market = { ...coin, base: "ETH", symbol: "ETHUSDT", source: "waiting", quality: "waiting",
    price: "0", bid: "0", ask: "0", open: false, observed_at: 0, age_seconds: null };
  const paused: Market = { ...coin, base: "SOL", symbol: "SOLUSDT", quality: "stale", open: false, age_seconds: 20 };
  const markets = [coin, gold, fx, pending, paused];
  await page.route("**/api/v1/exchange/markets**", route => {
    const params = new URL(route.request().url()).searchParams;
    const symbol = params.get("symbol");
    const market = markets.find(m => m.symbol === symbol);
    if (symbol && !market) return route.fulfill({ status: 404 });
    return route.fulfill({ json: { ...quotes, markets, source: "trial_quotes", detail: !market ? undefined : {
      ...quotes.detail, symbol, timeframe: params.get("timeframe"), book_kind: market === fx ? "simulated" : "public",
      book: market === pending ? { asks: [], bids: [] } : quotes.detail!.book,
      candles: market === pending ? [] :
        [{ time: quotes.time, open: "49500", high: "50000", low: "49000", close: "49990", volume: market.volume }],
    } } });
  });
  await page.route("**/api/v1/exchange/mobile/quick", route => route.fulfill({ json: {
    owner: wallet.user.id, revision: 1, amounts: ["100"], symbols: ["XGUSD", "BTCUSDT"],
  } }));
  await page.route("**/api/v1/exchange/replay**", route => route.fulfill({ json: {
    source: fx.source, book_kind: "simulated", samples: [{ time: quotes.time, price: fx.price, bid: fx.bid, ask: fx.ask }],
  } }));
  await page.goto("/");
  const banner = page.locator(".source-banner");
  await expect(banner).toHaveCount(0);
  await expect(page.locator(".trial-home")).toContainText("加密货币、大宗商品、股票和外汇的最新报价");
  await expect(page.locator(".trend-card")).toHaveCount(2);
  await expect(page.locator(".trending")).toContainText("可排名 2/5");
  await expect(page.locator("#faq")).toContainText("96 根已收盘");
  await expect(page.locator("#faq")).not.toContainText("本机");
  const homeGold = page.locator('.home-markets .market-row a[href="/futures/XAUUSD"] .quote-feed');
  await expect(homeGold).not.toContainText("xyz 永续参考");
  await expect(homeGold).not.toHaveText(/^\d+s$/);
  await expect(homeGold).toHaveAttribute("title", /xyz:GOLD.*UTC/);
  await expect(page.locator(".trend-cards")).not.toContainText("xyz 永续参考");
  await fits(page);
  await page.goto("/markets");
  const row = (symbol: string) => page.locator('.market-row a[href="/futures/' + symbol + '"]');
  await expect(row(coin.symbol)).toContainText("Binance Spot");
  await expect(row(gold.symbol)).not.toContainText("xyz 永续参考");
  await expect(row(fx.symbol)).toContainText("gTrade 合约标记价");
  await expect(row(fx.symbol).locator(".change")).toHaveText("—");
  await expect(row(fx.symbol)).toContainText("95/96");
  await expect(page.locator(".ranking-note")).toContainText("可排名 2/5");
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("trial-markets.png") });
  if (info.project.use.isMobile) {
    const coverage = page.locator(".ranking-note");
    await expect(coverage).toHaveAttribute("aria-expanded", "false");
    await expect.poll(() => row(gold.symbol).evaluate(node =>
      node.getBoundingClientRect().bottom <= document.querySelector(".mobile-dock")!.getBoundingClientRect().top)).toBe(true);
    await coverage.click();
    await expect(page.locator(".ranking-help")).toBeVisible();
    await coverage.click();
  }
  await expect(row(pending.symbol).locator(".quote")).toContainText("—");
  await expect(row(pending.symbol)).toContainText("等待报价");
  await expect(row(paused.symbol)).toContainText("已延迟");
  await expect(page.locator(".all-markets")).not.toContainText("XGUSD");
  await fits(page);
  await page.getByRole("button", { name: "热力图" }).click();
  await expect(page.locator(".heat-board .quote-feed")).toHaveCount(markets.length);
  await fits(page);
  await page.getByRole("button", { name: "异动排行" }).click();
  await expect(page.locator(".move-board a")).toHaveCount(2);
  await expect(page.locator('.move-board a[href="/futures/AUDUSD"]')).toHaveCount(0);
  await page.goto("/trade/XAUUSD");
  await expect(page.locator(".feed-note")).toContainText("xyz:GOLD");
  await expect(page.locator(".feed-note")).toContainText("已收盘");
  await expect(page.locator(".feed-note")).toContainText("永续合约参考价");
  await expect(page.locator(".candle-comparison")).toContainText("永续盘口中间价 50,000.00 · 最新 K 线收盘价 49,990.00");
  if (info.project.use.isMobile) await page.locator(".mobile-trade-tabs").getByText("图表").click();
  await expect(page.locator(".indicator-tools").getByText("VWAP")).toBeDisabled();
  await fits(page);
  await page.goto("/trade/AUDUSD");
  await expect(page.locator(".feed-note")).toContainText("gTrade 合约标记价");
  await expect(page.locator(".feed-note")).toContainText("外汇报价源未提供成交量");
  if (info.project.use.isMobile) await page.locator(".mobile-trade-tabs").getByText("图表").click();
  await page.getByRole("button", { name: "行情回放" }).click();
  await expect(page.locator(".replay")).toContainText("盘口和买卖价为估算值");
  await page.locator(".replay .dialog-close").click();
  if (info.project.use.isMobile) await page.locator(".mobile-trade-tabs").getByText("盘口").click();
  await expect(page.locator(".order-book h3")).toContainText("估算盘口");
  await expect(page.locator(".recent")).toHaveCount(0);
  await fits(page);
  await page.goto("/trade/XGUSD");
  await expect(page.getByText("未找到交易对")).toBeVisible();
  await page.goto("/quick");
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL(url => url.pathname === "/quick/BTCUSDT");
  await expect(page.locator(".quick-tabs")).not.toContainText("XGUSD");
  const picker = page.getByLabel("切换交易对", { exact: true });
  await picker.selectOption(pending.symbol);
  await expect(page.locator(".quick-spread")).not.toContainText("0.00");
  await expect(page.locator("#order form")).toHaveCount(0);
  await picker.selectOption(paused.symbol);
  await expect(page.locator(".feed-note")).toContainText("暂停下单和撮合");
  await expect(page.locator("#order").getByText("预览订单")).toBeDisabled();
  await picker.selectOption(coin.symbol);
  await page.locator("#order").getByRole("button", { name: "100", exact: true }).click();
  await expect(page.locator("#order").getByText("预览订单")).toBeEnabled();
  await fits(page);
  for (const href of ["/venues", "/connections", "/classic/"]) {
    await expect(page.locator('a[href="' + href + '"]')).toHaveCount(0);
  }
  expect(posts).toEqual(["/auth/login"]);
});

test("public trial registration requires only an email and password", async ({ page }) => {
  const posts = await mockTrial(page, false, true, true);
  await page.goto("/");
  await expect(page.locator(".trial-home")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("受邀注册");
  await page.locator('.trial-home a[href="/register"]').first().click();
  const form = page.locator(".auth-form");
  await expect(form.getByLabel("邀请码")).not.toBeVisible();
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await fits(page);
  const register = page.waitForRequest(r => r.url().endsWith("/auth/register"));
  await form.getByRole("button", { name: "注册", exact: true }).click();
  expect((await register).postDataJSON()).toEqual({ email, password });
  await expect(page.locator(".trial-home .trial-balance")).toBeVisible();
  await expect(page.locator(".trial-home .trial-steps")).toHaveCount(0);
  expect(posts).toEqual(["/auth/register", "/auth/login"]);
});

test("wide browsing keeps prices, navigation and footer in the same column without shrinking the desk", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop");
  await mockTrial(page);
  for (const path of ["/", "/markets"]) {
    await page.goto(path);
    const panel = page.locator(path === "/" ? ".homepage" : ".all-markets");
    await expect(panel).toBeVisible();
    for (const width of [1440, 1920, 2560, 3440]) {
      await page.setViewportSize({ width, height: 1080 });
      const bounds = (await panel.boundingBox())!;
      const availableWidth = await page.evaluate(() => document.documentElement.clientWidth);
      expect(bounds.width).toBeCloseTo(availableWidth - 32, 0);
      expect(2 * bounds.x + bounds.width).toBeCloseTo(availableWidth, 0);
      for (const selector of [".site-header .brand", ".footer-columns"]) {
        const left = (await page.locator(selector).first().boundingBox())!.x;
        expect(Math.abs(left - bounds.x)).toBeLessThan(12);
      }
      if (path === "/markets") {
        const name = (await panel.locator(".asset-name").first().boundingBox())!;
        expect(Math.abs(name.x - (bounds.x + 0.35 * bounds.width))).toBeLessThan(3);
      }
      await fits(page);
    }
    await page.locator(".site-header .more > button").click();
    const menu = (await page.locator(".tool-directory").boundingBox())!;
    expect(menu.x).toBeGreaterThanOrEqual(0);
    expect(menu.x + menu.width).toBeLessThanOrEqual(3440);
  }
  await page.goto("/trade/BTCUSDT");
  await expect(page.locator(".trade-layout")).toBeVisible();
  expect((await page.locator(".trade-layout").boundingBox())!.width).toBeGreaterThan(3300);
  await fits(page);
});

test("trial home guides an invited customer through a supervised first order and refreshes progress", async ({ page }) => {
  const posts = await mockTrial(page);
  await page.goto("/");
  const hero = page.locator(".trial-home");
  await expect(hero.getByRole("heading", { name: "一个账户，连接全球市场" })).toBeVisible();
  await hero.getByText("账户余额如何使用？").click();
  await expect(hero.getByText(/初始额度由邀请人设置/)).toBeVisible();
  await expect(hero).not.toContainText("10,000 USDT");
  await fits(page);
  await hero.getByRole("link", { name: "注册", exact: true }).click();
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("邀请码").fill(code);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "注册", exact: true }).click();
  const steps = hero.getByRole("region", { name: "试用进度" });
  await expect(steps).toContainText("2 / 3");
  await expect(hero.getByRole("link", { name: "意见反馈" })).toHaveAttribute("href", "/support?feedback=1");
  await fits(page);
  await hero.getByRole("link", { name: "试试快捷交易" }).click();
  const ticket = page.locator("#order");
  await ticket.getByRole("button", { name: "100", exact: true }).click();
  await ticket.getByRole("button", { name: "预览订单" }).click();
  expect(posts).toEqual(["/auth/register", "/auth/login"]);
  const posted = page.waitForResponse(r => r.url().endsWith("/exchange/orders") && r.request().method() === "POST");
  await page.getByRole("button", { name: "确认下单" }).click();
  expect((await posted).request().postDataJSON()).toMatchObject({ symbol: "BTCUSDT", product: "spot" });
  await page.goBack();
  await expect(steps).toContainText("3 / 3");
  await expect(hero.getByRole("link", { name: "查看订单记录" })).toHaveAttribute("href", "/orders");
  await page.reload();
  await expect(steps).toContainText("3 / 3");
  expect(posts).toEqual(["/auth/register", "/auth/login", "/exchange/orders"]);
  await fits(page);
});

test("trial visitors recover by email and register using only the invitation from their inbox", async ({ page }) => {
  const posts = await mockTrial(page);
  await page.goto("/recover");
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByRole("button", { name: "发送重置码" }).click();
  await expect(form.getByRole("status")).toContainText("15 分钟");
  await form.getByLabel("邮箱重置码").fill(code);
  await form.getByLabel("新密码", { exact: true }).fill(password);
  await form.getByLabel("确认新密码").fill(password);
  await fits(page);
  await form.getByRole("button", { name: "重置密码" }).click();
  await expect(form).toContainText("密码已重置");
  expect(posts).toEqual(["/auth/trial/request-reset", "/auth/trial/reset"]);
  await page.goto("/account");
  await form.getByRole("link", { name: "去注册", exact: true }).click();
  await expect(form.getByLabel("邀请码")).toHaveValue("");
  await expect(form).toContainText("真实充值、提现和交易所账户连接尚未开通");
  await fits(page);
  await form.getByLabel("邮箱", { exact: true }).fill(email);
  await form.getByLabel("邀请码").fill(code);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "注册", exact: true }).click();
  const accountEmail = page.locator(".ac-person strong");
  await expect(accountEmail).toBeVisible();
  await expect(accountEmail).toContainText(email);
  expect(posts.slice(2)).toEqual(["/auth/register", "/auth/login"]);
  for (const href of ["/venues", "/connections", "/invitations", "/developer", "/classic/"]) {
    await expect(page.locator('a[href="' + href + '"]')).toHaveCount(0);
    await page.goto(href);
    await expect(page).toHaveURL(url => url.pathname === "/");
  }
});

test("trial administrators confirm invitations and see refreshed status after revocation", async ({ page }) => {
  const posts = await mockTrial(page, true);
  await page.goto("/admin");
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(adminEmail);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "登录", exact: true }).click();
  await page.locator(".gk-invitations > summary").click();
  const panel = page.getByRole("region", { name: "客户试用邀请" });
  const sidebar = page.locator(".gk-side");
  await expect(sidebar).toBeAttached();
  if (!await sidebar.isVisible()) await page.getByRole("button", { name: "展开菜单" }).click();
  await expect(sidebar).toBeVisible();
  await expect(sidebar.getByRole("link", { name: "用户列表" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator('a[href*="/admin/nile-funding"]')).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("Nile");
  await expect(sidebar.locator('a[href*="/admin/real-funding?"]')).toHaveCount(0);
  await expect(sidebar.locator('a[href="/admin?tab=options"]')).toBeVisible();
  await fits(page);
  if (await sidebar.getByRole("button", { name: "关闭" }).isVisible()) await page.keyboard.press("Escape");
  await panel.getByRole("button", { name: "邀请客户" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("邮箱", { exact: true }).fill(email);
  await dialog.getByLabel("试用批次").fill("cohort-9");
  await dialog.getByLabel("管理员密码").fill(password);
  await dialog.getByRole("button", { name: "发送邀请" }).click();
  await expect(panel).toContainText("邀请已提交");
  const funnel = panel.getByRole("group", { name: "客户试用进度" });
  const filtered = page.waitForResponse(r => r.url().endsWith(invitations + "?batch=cohort-9"));
  await funnel.getByRole("combobox").selectOption("cohort-9");
  expect((await filtered).ok()).toBe(true);
  await expect(funnel).toContainText("0.0%");
  await panel.locator("summary").click();
  await expect(panel.getByText(email)).toBeVisible();
  await fits(page);
  await panel.getByRole("button", { name: "撤销邀请" }).click();
  await dialog.getByLabel("管理员密码").fill(password);
  await dialog.getByRole("button", { name: "撤销邀请" }).click();
  await expect(panel.getByText("已撤销", { exact: true })).toBeVisible();
  expect(posts).toEqual(["/auth/login", invitations, invitations + "/example/revoke"]);
});

test("trial admins share manual invitations without SMTP and customers redeem a private link", async ({ page, context }) => {
  const posts = await mockTrial(page, true, true);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
      writeText: async (text: string) => { (window as Window & { copied?: string }).copied = text; },
    } });
  });
  const copied = () => page.evaluate(() => (window as Window & { copied?: string }).copied);
  await page.goto("/admin");
  const form = page.locator(".auth-form");
  await form.getByLabel("邮箱", { exact: true }).fill(adminEmail);
  await form.getByLabel("密码", { exact: true }).fill(password);
  await form.getByRole("button", { name: "登录", exact: true }).click();
  await page.locator(".gk-invitations > summary").click();
  const panel = page.getByRole("region", { name: "客户试用邀请" });
  await expect(panel.getByText(/外部邮件未启用/)).toBeVisible();
  await panel.getByRole("button", { name: "生成邀请码" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("生成数量").fill("2");
  await dialog.getByLabel("有效期（天）").fill("14");
  await dialog.getByLabel("初始额度（USDT）").fill("12345");
  await dialog.getByLabel("管理员密码").fill(password);
  await dialog.getByRole("button", { name: /生成邀请码 × 2/ }).click();
  await expect(dialog.getByText(code)).toBeVisible();
  await dialog.getByRole("button", { name: "复制全部邀请码" }).click();
  await expect.poll(copied).toBe(code + "\n" + "cd".repeat(16));
  await dialog.getByRole("button", { name: "复制邀请链接" }).first().click();
  const link = new URL("/register#invite=" + code, page.url()).href;
  await expect.poll(copied).toBe(link);
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  await fits(page);
  await dialog.getByRole("button", { name: "我已保存" }).click();
  await expect(page.getByText(code)).toHaveCount(0);
  expect(posts).toEqual(["/auth/login", invitations + "/manual"]);

  const guest = await context.newPage();
  const guestPosts = await mockTrial(guest);
  const urls: string[] = [];
  guest.on("request", req => { urls.push(req.url()); });
  await guest.goto(link);
  await expect(guest).toHaveURL(url => url.pathname === "/register" && !url.hash);
  await expect(guest.getByLabel("邀请码")).toHaveValue(code);
  await guest.getByLabel("邮箱", { exact: true }).fill(email);
  await guest.getByLabel("密码", { exact: true }).fill(password);
  const register = guest.waitForRequest(req => req.url().endsWith("/auth/register"));
  await guest.getByRole("button", { name: "注册", exact: true }).click();
  expect((await register).postDataJSON()).toEqual({ email, password, trial_code: code });
  await expect(guest.getByRole("region", { name: "试用进度" })).toBeVisible();
  expect(guestPosts).toEqual(["/auth/register", "/auth/login"]);
  expect(urls.some(url => url.includes(code))).toBe(false);
  expect(await guest.evaluate(() => JSON.stringify([localStorage, sessionStorage, history.state]))).not.toContain(code);
});
