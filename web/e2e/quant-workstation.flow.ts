import { expect, test } from "@playwright/test";
import { registerForExchange } from "./exchangeRegistration";

test("lock a study, reload the workspace and verify the same inputs and timing checks", async ({ page }, info) => {
  await registerForExchange(page, "/register", crypto.randomUUID());
  await page.goto("/research");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  // The first synthetic history request also starts the local research worker.
  await expect(button("锁定实验")).toBeEnabled();
  const watch = (endpoint: string) => page.waitForResponse(
    r => r.request().method() === "POST" && r.url().endsWith("/exchange/research" + endpoint), { timeout: 40_000 });
  const locking = watch("/lock");
  await button("锁定实验").click();
  const locked = await locking;
  expect(locked.ok()).toBeTruthy();
  const lock = await locked.json();
  await expect(button("运行锁定实验")).toBeEnabled();
  await expect(page.getByLabel(/手续费/)).toBeDisabled();
  await page.reload();
  await expect(button("运行锁定实验")).toBeEnabled();
  const saving = watch("");
  await button("运行锁定实验").click();
  const saved = await saving;
  expect(saved.ok()).toBeTruthy();
  expect(saved.request().postDataJSON()).toEqual({
    ...locked.request().postDataJSON(), experiment_lock: lock.experiment_lock,
  });
  const report = await saved.json();
  expect(report.result.audit.experiment).toBe(lock.experiment_lock);
  expect(report.result.audit.windows).toBeGreaterThan(0);
  expect(report.result.audit.prefixes).toBeGreaterThan(0);
  await page.locator(".study-checks summary").click();
  await expect(page.locator(".study-checks")).toContainText(report.result.audit.output);
  await page.locator(".study-monitor summary").click();
  await expect(page.getByRole("link", { name: "管理模拟策略" })).toHaveAttribute("href", "/strategies?tab=mine");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport!.width);
});
