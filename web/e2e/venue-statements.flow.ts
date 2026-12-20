import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import { liveFixture, portfolioFixture } from "./venueFixture";
import type { Overview } from "../src/exchange/venueModel";

test.use({ serviceWorkers: "block" });

test("trace an unexplained close to the scoped order and a single support case", async ({ page }, info) => {
  const base = "/api/v1/exchange/venues";
  const responses = await registerForExchange(page, "/venues", crypto.randomUUID());
  await expect.poll(() => responses.get(base)?.status()).toBe(200);
  const snapshot: Overview = await responses.get(base)!.json();
  const account = { ...liveFixture(), armed: false, writable: false, matched: false, changes: ["ledger_difference"] };
  const day = 21345, through = day * 86400 + 43200;
  const point = (diff: number, usdt: string) => ({ at: through + diff, usdt, unpriced: ["ALT"] });
  const today = { day, through, date: "2028-06-10", blocked: true, closing: point(0, "300") };
  const prior = { ...today, day: day - 1, through: through - 86400, date: "2028-06-09", blocked: false,
    closing: point(-86400, "325") };
  const reference = crypto.randomUUID();
  const writes: string[] = [];
  const errors: Error[] = [];
  page.on("pageerror", e => errors.push(e));
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname.slice(base.length);
    if (req.method() === "POST") {
      writes.push(path);
      if (path === "/qa-only/statements/" + reference + "/ticket" && req.postData() === "{}")
        return route.fulfill({ json: { ticket_id: 52 } });
      return route.abort();
    }
    if (!path) return route.fulfill({ json: { ...snapshot, accounts: [account], total_usdt: "300", risk: portfolioFixture(account) } });
    if (path !== "/qa-only/statements") return route.abort();
    const current = Number(url.searchParams.get("day")) !== day - 1;
    return route.fulfill({ json: { owner_id: snapshot.owner_id, account: account.id, days: [today, prior],
      more: false, unresolved: today, statement: {
        ...(current ? today : prior), reference, ticket_id: writes.length ? 52 : null, opened_at: prior.through,
        issues: current ? ["ledger_difference", "intraday_gap"] : [], count: 1, offset: 0,
        gaps: current ? [{ asset: "USDT", observed_from: through - 3, at: through, observed: "300",
          expected: "304.99", difference: "-4.99" }] : [],
        points: current ? [point(-3000, "325"), point(-2000, "314"), point(-900, "318"), today.closing] : [prior.closing],
        lines: [{ asset: "USDT", opening: "325", trade: "-20", pnl: "0", funding: "0", external: "0", fee: "-0.01",
          expected: "304.99", closing: current ? "300" : "304.99", difference: current ? "-4.99" : "0" }],
        entries: [{ id: "129087652112922116", at: through - 900, millisecond: 7, kind: "fill", side: "BUY", price: "2000",
          quantity: "0.01", product: "spot", symbol: "ETHUSDT", order_id: "73", legs: [
            { asset: "ETH", role: "trade", amount: "0.01" }, { asset: "USDT", role: "trade", amount: "-20" },
            { asset: "USDT", role: "fee", amount: "-0.01" }] }],
      } } });
  });
  await page.goto("/venues?account=qa-only&tab=statements");
  const panel = page.locator(".live-page");
  const button = (name: string) => panel.getByRole("button", { name, exact: true });
  await expect(panel.locator(".statement-panel")).toContainText("-4.99");
  await expect(panel).toContainText("11:45:00.007");
  await expect(panel.locator(".statement-issue")).toContainText("11:59:57 – ");
  await expect(panel.getByRole("img", { name: /已估值资产曲线/ })).toBeVisible();
  await expect(panel.getByRole("link", { name: "#73" })).toHaveAttribute("href",
    "/order-center?environment=live&account=qa-only&symbol=ETHUSDT&q=73");
  await expect(panel).toContainText("ALT");
  await button("每日收盘").click();
  await panel.getByLabel("对账日").selectOption(String(day - 1));
  await expect(button("创建差异工单")).toHaveCount(0);
  await panel.getByRole("button", { name: /查看未核对日期/ }).click();
  await expect(button("创建差异工单")).toBeEnabled();
  expect(writes).toEqual([]);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("statements.png"), fullPage: true });
  await button("创建差异工单").click();
  await expect(panel.getByRole("link", { name: /查看工单 #52/ })).toHaveAttribute("href", "/support?ticket=52");
  expect(writes).toEqual(["/qa-only/statements/" + reference + "/ticket"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  expect(errors).toEqual([]);
});
