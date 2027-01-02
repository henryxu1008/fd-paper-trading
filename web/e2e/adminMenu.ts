import { expect, type Page } from "@playwright/test";

export async function openAdminSection(page: Page, name: string) {
  const menu = page.getByRole("navigation", { name: "管理后台" });
  await expect(page.locator(".gk-side nav")).toBeAttached();
  if (!await menu.isVisible()) await page.getByRole("button", { name: "展开菜单" }).click();
  await menu.getByRole("link", { name, exact: true }).click();
}
