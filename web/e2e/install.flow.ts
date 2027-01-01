import { expect, test } from "@playwright/test";

test("install guidance and a reconnect-only offline page keep private routes out of caches", async ({ page, context }) => {
  await page.goto("/#app");
  const logo = page.locator(".site-header .brand img");
  await expect(logo).toBeVisible();
  await expect.poll(() => logo.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(224);
  await expect(page.locator('link[rel="icon"]')).toHaveAttribute("href", "/fd-paper-192.png");
  await expect(page.locator('link[rel="manifest"]')).toHaveAttribute("href", "/manifest.webmanifest");
  const manifest = await (await page.request.get("/manifest.webmanifest")).json();
  expect(manifest).toMatchObject({ name: "FD Paper", scope: "/", start_url: "/", display: "standalone" });
  expect(manifest.shortcuts).toEqual([{ name: "快捷交易", url: "/quick" }, { name: "消息中心", url: "/messages" }]);
  expect(manifest.icons.map((icon: { sizes: string }) => icon.sizes)).toEqual(["192x192", "512x512"]);
  await page.waitForFunction(() => !!navigator.serviceWorker?.controller);
  const browser = await context.newCDPSession(page);
  await browser.send("Page.enable");
  expect((await browser.send("Page.getAppManifest")).errors).toEqual([]);
  expect((await browser.send("Page.getInstallabilityErrors")).installabilityErrors).toEqual([]);
  await browser.detach();
  await page.getByRole("button", { name: "安装 FD Paper" }).click();
  const guide = page.getByRole("dialog", { name: "安装 FD Paper" });
  await expect(guide).toContainText("Safari");
  await expect(guide).toContainText("Android");
  // Headless browsers cannot expose a native prompt. Test the user-gesture
  // handoff with a one-use event while keeping the real service worker.
  await page.evaluate(() => {
    const event = Object.assign(new Event("beforeinstallprompt", { cancelable: true }), {
      prompt: async () => { window.dispatchEvent(new Event("appinstalled")); },
      userChoice: Promise.resolve({ outcome: "accepted" }),
    });
    window.dispatchEvent(event);
  });
  await guide.getByRole("button", { name: "立即安装" }).click();
  await expect(page.getByRole("button", { name: "已安装 FD Paper" })).toBeVisible();
  await page.goto("/markets");
  await expect(page.locator(".site-header")).toBeVisible();
  await expect(page.locator("meta[name=fd-paper-offline]")).toHaveCount(0);
  const cached = await page.evaluate(async () => {
    const entries = await Promise.all((await caches.keys()).map(async name => (await caches.open(name)).keys()));
    return entries.flat().map(request => new URL(request.url).pathname).sort();
  });
  expect(cached).toEqual(["/fd-paper-180.png", "/fd-paper-192.png", "/fd-paper-512.png", "/manifest.webmanifest", "/offline.html"]);
  await context.setOffline(true);
  try {
    await page.reload();
    await expect(page.getByRole("heading", { name: "暂时无法连接交易服务" })).toBeVisible();
    await expect(page.locator("meta[name=fd-paper-offline]")).toHaveAttribute("content", "1");
    await expect(page.locator(".site-header")).toHaveCount(0);
    expect(await page.evaluate(() => fetch("/api/v1/exchange/portfolio").then(() => false, () => true))).toBe(true);
  } finally {
    await context.setOffline(false);
  }
  // One public GET restores the same route. A network change must not
  // submit anything from an old page.
  await expect(page.locator(".site-header")).toBeVisible();
  await expect(page).toHaveURL(/\/markets$/);
});

test("offline notice ignores an unavailable server, avoids retries and allows a manual reconnect", async ({ page, context }) => {
  const writes: string[] = [];
  page.on("request", r => { if (r.method() !== "GET") writes.push(r.method()); });
  await page.goto("/markets?cat=crypto");
  await page.waitForFunction(() => !!navigator.serviceWorker?.controller);
  await context.setOffline(true);
  try {
    await page.reload();
    await expect(page.locator("meta[name=fd-paper-offline]")).toHaveCount(1);
    await page.route("**/health", route => route.fulfill({ status: 503, json: { status: "unavailable" } }));
    const probe = page.waitForResponse(r => r.url().endsWith("/health"));
    await context.setOffline(false);
    expect((await probe).status()).toBe(503);
    await expect(page.getByRole("button", { name: "重新连接" })).toBeVisible();
  } finally {
    await context.setOffline(false);
    await page.unroute("**/health");
  }
  await page.getByRole("button", { name: "重新连接" }).click();
  await expect(page.locator(".site-header")).toBeVisible();
  expect(writes).toEqual([]);
  await expect(page).toHaveURL(/\/markets\?cat=crypto$/);
});
