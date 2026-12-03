/**
 * The empty state against an empty database (project `empty`: API :8001, dashboard :5174):
 * before the first analysis, every page says when it runs, and nothing can start one.
 */
import { expect, test } from "./fixtures";

test("no analysis yet: says when the first one runs", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "No analysis yet" })).toBeVisible();
  await expect(page.getByText(/The first analysis \(W\d+\) runs automatically on/)).toBeVisible();
  await expect(page.getByRole("banner").getByRole("status")).toContainText(/Next analysis/);
  // pages that need an analysis aren't links yet, and nothing can start one
  const nav = page.getByRole("navigation", { name: "Primary" });
  await expect(nav.getByRole("link", { name: /Themes/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /run|analy[sz]e/i })).toHaveCount(0);
});

test("no analysis yet: a pinned link explains itself", async ({ page }) => {
  await page.goto("/analyses/2026-W48/reports");
  await expect(page.getByRole("heading", { name: "No W48 analysis" })).toBeVisible();
});
