import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("two users sharing one browser keep their own spaces, orders, and CSV files", async ({ page }, info) => {
  const peer = await page.context().newPage();
  const pages = [page, peer];
  async function inspect(tab: Page) {
    await tab.goto("/account");
    await tab.getByRole("button", { name: "个人空间" }).click();
    const card = tab.getByRole("region", { name: "个人空间" });
    await expect(card.getByText("计算任务")).toBeVisible();
    await expect(card.locator("meter")).toHaveCount(4);
    await expect(card.getByText(/每秒 5 次/)).toBeVisible();
    const id = card.locator("code");
    await expect(id).toHaveText(/^[0-9a-f-]{36}$/);
    expect(await tab.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
    if (process.env.FD_EXCHANGE_CAPTURE && tab === page) {
      await tab.screenshot({ path: info.outputPath("workspace.png") });
    }
    return id.innerText();
  }
  async function place(tab: Page, quantity: string) {
    const order = tab.locator("#order");
    await order.getByPlaceholder("0.00", { exact: true }).fill(quantity);
    const posted = tab.waitForResponse(r => r.request().method() === "POST" &&
      new URL(r.url()).pathname === "/api/v1/exchange/orders");
    await order.getByRole("button", { name: "买入 BTC" }).click();
    const result = await (await posted).json();
    expect(result.event).toBe("BUY");
    return result.id as string;
  }
  async function records(tab: Page) {
    await tab.goto("/orders");
    if (info.project.use.isMobile) await tab.getByRole("button", { name: /筛选条件/ }).click();
    const download = tab.waitForEvent("download");
    await tab.getByRole("button", { name: "导出 CSV" }).click();
    const file = await download;
    expect(await file.failure()).toBeNull();
    return readFile(await file.path(), "utf8");
  }

  try {
    await Promise.all(pages.map(tab => registerForExchange(tab, "/register", crypto.randomUUID())));
    const ids = await Promise.all([place(page, "0.001"), place(peer, "0.002")]);
    expect(ids[0]).not.toBe(ids[1]);
    const spaces = await Promise.all(pages.map(inspect));
    expect(spaces[0]).not.toBe(spaces[1]);
    const files = await Promise.all(pages.map(records));
    for (const i of [0, 1]) {
      expect(files[i]).toContain(ids[i]);
      expect(files[i]).not.toContain(ids[1 - i]);
    }
  } finally {
    await peer.close();
  }
});
