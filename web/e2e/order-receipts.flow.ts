import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import type { CenterOrder, Detail, Page } from "../src/exchange/orderCenterModel";

test.use({ serviceWorkers: "block" });

test("busy order completes in place and the remaining canceled order still reports liquidation", async ({ page }, info) => {
  const base = "/api/v1/exchange/order-center";
  const responses = await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/order-center");
  const center = page.locator(".order-center"), detail = center.locator(".oc-detail");
  await expect(center.getByText("没有符合条件的订单")).toBeVisible();
  const original: Page = await responses.get(base)!.json();
  const now = Math.floor(Date.now() / 1000);
  const busy: CenterOrder = {
    reference: crypto.randomUUID(), environment: "demo", origin: "demo", account: null, current_account: null,
    venue: "okx", site: "global", source: "manual", symbol: "BTCUSDT", quote: "USDT", product: "spot",
    quantity: "1", filled: "0", side: "BUY", price: "50200", status: "unknown", active: true, busy: true,
    recoverable: true, updated_at: now, attention: "unknown", client_id: null, venue_order_id: null,
  };
  const canceled: CenterOrder = {
    ...busy, reference: crypto.randomUUID(), environment: "paper", origin: "paper", venue: null, site: null,
    symbol: "USDJPY", quote: "JPY", product: "futures", quantity: "2", filled: "1", side: "LONG", price: "150",
    status: "CANCELLED", active: false, busy: false, recoverable: false, attention: "liquidated", updated_at: now - 1,
  };
  const canceledDetail: Detail = { owner_id: original.owner_id, order: canceled, attributed: null, fees: [],
    events: [
      { operation: "ledger", at: now - 5, kind: "OPEN", quantity: "1", price: "149.5", fee: "-0.11", fee_asset: "USDT",
        levels: [{ quantity: "0.5", price: "149" }, { quantity: "0.5", price: "150" }] },
      { operation: "ledger", at: now - 3, kind: "CANCEL" },
      { operation: "ledger", at: now - 1, kind: "LIQUIDATED", quantity: "1", price: "129" },
    ] };
  const unexpected: string[] = [];
  await page.context().route(url => url.pathname.startsWith(base)
    || /^\/api\/v1\/exchange\/(venues|connections)\//.test(url.pathname), route => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === "GET") {
      if (url.pathname === base) {
        const items = [busy, canceled].filter(r => url.searchParams.get("view") !== "attention" || r.attention);
        return route.fulfill({ json: { ...original, items } });
      }
      if (url.pathname === base + "/demo/" + busy.reference)
        return route.fulfill({ json: { owner_id: original.owner_id, order: busy, events: [], fees: [], attributed: null } });
      if (url.pathname === base + "/paper/" + canceled.reference) return route.fulfill({ json: canceledDetail });
    }
    unexpected.push(req.method() + " " + url.pathname);
    return route.abort();
  });
  await center.getByRole("button", { name: "需要核对", exact: true }).click();
  const rows = center.locator(".oc-row");
  await expect(rows).toHaveCount(2);
  await rows.filter({ hasText: "BTCUSDT" }).click();
  await expect(detail).toContainText("正在核验中");
  await expect(detail).toContainText("0 / 1");
  Object.assign(busy, { busy: false, active: false, recoverable: false, filled: "1", status: "filled", attention: null });
  // Let the real TanStack Query interval run. No user refresh or manual recovery.
  await expect(detail.locator(".oc-header")).toContainText("全部成交", { timeout: 15000 });
  await expect(rows).toHaveCount(1);
  await expect(detail).toContainText("1 / 1");
  if (info.project.use.isMobile) await detail.getByRole("button", { name: "返回订单列表" }).click();
  await expect(rows).toContainText("已撤单");
  await expect(rows).toContainText("已触发强平");
  await rows.click();
  await expect(detail.locator(".oc-header")).toContainText("USDJPY");
  await expect(detail).toContainText("已触发强平");
  await expect(detail).toContainText("撤单解冻");
  await expect(detail).toContainText("强制平仓");
  await expect(detail).toContainText("1 × 129 JPY");
  await expect(detail).toContainText("-0.11 USDT");
  await detail.locator("summary").click();
  await expect(detail.getByText("0.5 × 149 JPY")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  expect(unexpected).toEqual([]);
});
