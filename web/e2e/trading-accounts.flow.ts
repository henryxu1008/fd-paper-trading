import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";
import { liveFixture, portfolioFixture } from "./venueFixture";

test.use({ serviceWorkers: "block" });

test("switch terminal accounts and hand off only the selected instrument", async ({ page }, info) => {
  const writes: string[] = [];
  const base = "/api/v1/exchange/";
  const account = liveFixture();
  const spot = { ...account.instruments[0], symbol: "BTCUSDT" };
  account.instruments.push(spot);
  account.balances.push({ asset: "BTC", free: "0.005", total: "0.005", locked: "0", price: "50000" });
  await registerForExchange(page, "/register", crypto.randomUUID());

  // Keep all order writes in this test inside the browser. Only the isolated
  // loopback server can supply a signed-in owner's local overview.
  await page.context().route(url => url.pathname.startsWith(base), async route => {
    const req = route.request(), path = new URL(req.url()).pathname.slice(base.length);
    if (req.method() !== "GET") {
      writes.push(path);
      return route.abort();
    }
    if (path !== "venues") return route.continue();
    const res = await route.fetch();
    return route.fulfill({ json: { ...await res.json(), accounts: [account],
      public_quotes: true, risk: portfolioFixture(account) } });
  });
  const choose = page.getByRole("button", { name: "切换交易账户" });
  const panel = page.locator("#order");
  const size = panel.getByRole("textbox", { name: "数量 BTC", exact: true });
  const select = async (name: RegExp) => {
    await choose.click();
    await page.getByRole("dialog").getByRole("button", { name }).click();
  };
  await size.fill("0.003");
  await select(/OKX Demo/);
  await expect(panel).toContainText("OKX Demo");
  await expect(size).toHaveCount(0);
  await expect(panel.getByRole("link", { name: "查看该品种订单" })).toHaveAttribute("href",
    "/order-center?environment=demo&venue=okx&symbol=BTCUSDT");
  await select(/本机模拟账户/);
  await expect(size).toHaveValue("");
  await size.fill("0.004");
  await select(/OKX · qa-only/);
  await expect(panel).toContainText("0.005 BTC");
  await expect(page.locator(".activity")).toHaveCount(0);
  await page.keyboard.press("Shift+p");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
  await panel.getByRole("link", { name: /打开账户委托页/ }).click();
  await expect(page).toHaveURL(/venues\?account=qa-only&tab=orders&instrument=spot-BTCUSDT-cash$/);
  const target = page.locator(".live-ticket");
  await expect(target.getByLabel(/数量.*BTC/)).toHaveValue("");
  await expect(target.getByLabel("限价 (USDT)")).toHaveValue("");
  expect(writes).toEqual([]);
});
