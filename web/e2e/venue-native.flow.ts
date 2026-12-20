import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import { liveFixture, portfolioFixture } from "./venueFixture";
import type { Overview } from "../src/exchange/venueModel";

test.use({ serviceWorkers: "block" });

test("review both native OCO limits and amend a different partial order without replacement", async ({ page }, info) => {
  const base = "/api/v1/exchange/venues", password = crypto.randomUUID();
  const responses = await registerForExchange(page, "/venues", password);
  await expect.poll(() => responses.get(base)?.status()).toBe(200);
  const snapshot: Overview = await responses.get(base)!.json();
  const account = liveFixture();
  account.instruments[0].native = ["oco", "take_profit", "stop_loss", "trigger", "amend_price", "amend_quantity"];
  const ordinary = crypto.randomUUID();
  account.orders.push({
    product: "spot", symbol: "ETHUSDT", quantity: "0.03", price: "2980", side: "BUY", revision: 7,
    request_id: ordinary, client_id: crypto.randomUUID().replaceAll("-", ""), venue_order_id: "781",
    margin_mode: "cash", leverage: "1", position_mode: "net", reduce_only: false, plan_id: null,
    filled: "0.005", status: "partial", created_at: account.synced_at!,
  });
  const calls: string[] = [];
  const errors: Error[] = [];
  page.on("pageerror", e => errors.push(e));
  await page.context().route(url => url.pathname.startsWith(base), route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(base.length);
    if (request.method() === "GET" && !path)
      return route.fulfill({ json: { ...snapshot, accounts: [account], total_usdt: account.total_usdt,
        risk: portfolioFixture(account, account.orders.length === 1 ?
          { daily: "89.4", pending: "74.5", gross: "74.5", manual_room: "110.6" } :
          { daily: "150.8", pending: "135.9", gross: "135.9", manual_room: "49.2" }) } });
    if (request.method() !== "POST") return route.abort();
    const { confirmation, current_password, review_id, ...fields } = request.postDataJSON();
    if (confirmation !== "LIVE qa-only" || review_id !== account.review_id || current_password !== password)
      return route.abort();
    calls.push(path);
    if (path === "/qa-only/orders") {
      expect(fields.native).toEqual({ kind: "oco", trigger: "2940", stop_trigger: "3060", stop_price: "3070" });
      expect(fields.price).toBe("2950");
      account.orders.push({ ...fields, client_id: "fixture", revision: 1, group_id: "453", venue_order_id: null,
        plan_id: null, filled: "0", status: "open", created_at: account.synced_at! });
    } else if (path === "/qa-only/orders/" + ordinary + "/amend") {
      expect(fields).toEqual({ request_id: expect.any(String), revision: 7, quantity: "0.02", price: "2981" });
      Object.assign(account.orders[0], { quantity: "0.02", price: "2981", revision: 8, amended: true });
    } else return route.abort();
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto("/venues?account=qa-only&tab=orders");
  const panel = page.locator(".live-page");
  const button = (name: string) => panel.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const confirm = async () => {
    await dialog.getByLabel("当前密码").fill(password);
    const submit = dialog.getByRole("button", { name: /核对后确认/ });
    await expect(submit).toBeDisabled();
    await dialog.getByLabel(/手动输入/).fill("LIVE qa-only");
    await submit.click();
    await expect(dialog).toHaveCount(0);
  };
  await panel.getByLabel("委托类型").selectOption("oco");
  await panel.getByLabel("止盈触发价 (USDT)").fill("2940");
  await panel.getByLabel("止盈限价 (USDT)").fill("2950");
  await panel.getByLabel("数量 (ETH)").fill("0.02");
  await panel.getByLabel("止损触发价 (USDT)").fill("3060");
  await panel.getByLabel("止损限价 (USDT)").fill("3170");
  await expect(button("核对实盘委托")).toBeDisabled();
  await panel.getByLabel("止损限价 (USDT)").fill("3070");
  await button("核对实盘委托").click();
  await expect(dialog).toContainText("61.4 USDT");
  await expect(dialog).toContainText("3070");
  await expect(dialog).toContainText("2950");
  expect(calls).toEqual([]);
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("native-review.png") });
  await confirm();
  await expect(panel.locator(".records")).toContainText("OCO");
  await button("改单").click();
  await panel.getByLabel("新委托总量").fill("0.005");
  await expect(button("修改实盘委托")).toBeDisabled();
  await panel.getByLabel("新委托总量").fill("0.02");
  await panel.getByLabel("新限价 (USDT)").fill("2981");
  if (process.env.FD_EXCHANGE_CAPTURE) await page.screenshot({ path: info.outputPath("native-form.png"), fullPage: true });
  await button("修改实盘委托").click();
  await expect(dialog).toContainText("0.03 → 0.02");
  await expect(dialog).toContainText("2980 → 2981");
  await confirm();
  await expect(panel.locator(".records")).toContainText("已改单");
  expect(calls).toEqual(["/qa-only/orders", "/qa-only/orders/" + ordinary + "/amend"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  expect(errors).toEqual([]);
});
