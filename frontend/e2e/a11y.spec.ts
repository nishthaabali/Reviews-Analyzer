/**
 * Accessibility (implementation-plan.md F7): axe (WCAG 2.1 A and AA, which includes colour
 * contrast of the design tokens) on every page, and keyboard navigation.
 */
import AxeBuilder from "@axe-core/playwright";

import { expect, test } from "./fixtures";

const PAGES = [
  ["Overview", "/"],
  ["Themes & Insights", "/analyses/2026-W48/themes"],
  ["Theme detail", "/analyses/2026-W48/themes/T2"],
  ["Review Analytics", "/analyses/2026-W48/analytics?rating=1"],
  ["Weekly Trends", "/analyses/2026-W48/trends/2026-W45"],
  ["Reports & Exports", "/analyses/2026-W48/reports"],
] as const;

for (const [name, path] of PAGES) {
  test(`axe: ${name}`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await page.waitForLoadState("networkidle");
    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const summary = results.violations.map(
      (v) => `${v.id} (${v.impact}): ${v.nodes.length}× e.g. ${v.nodes[0]?.target.join(" ")}`,
    );
    expect(summary).toEqual([]);
  });
}

test("keyboard: the navigation and a chart drill-down work without a mouse", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Analysis summary" })).toBeVisible();
  const themes = page
    .getByRole("navigation", { name: "Primary" })
    .getByRole("link", { name: /Themes & Insights/ });
  await themes.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/themes$/);
  const segment = page.getByRole("link", { name: /^App Performance & Execution, Negative:/ });
  await segment.focus();
  await expect(segment).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/analytics\?theme=T2&sentiment=negative#reviews$/);
});
