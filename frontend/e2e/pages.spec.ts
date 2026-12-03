/**
 * F2–F7 in a real browser against the real API and W48 data: every tab, filters surviving a
 * reload, chart drill-down, a copied link reopening the same view, and export. Every API
 * request is checked to be a GET to a dashboard route (fixtures.ts).
 */
import { readFile } from "node:fs/promises";

import { expect, test } from "./fixtures";

const API = "http://localhost:8000/api/v1/analyses/2026-W48";

test("every tab shows the analysis's real data", async ({ page }) => {
  await page.goto("/");
  const summary = page.getByRole("region", { name: "Analysis summary" });
  await expect(summary.getByText("9,283")).toBeVisible();
  await expect(summary.getByText("2.90")).toBeVisible();
  await expect(page.getByRole("region", { name: "Top 5 Themes" })).toContainText(
    "App Performance & Execution",
  );
  await expect(page.getByRole("region", { name: "Key Recommendations" })).toContainText(
    "Add crash monitoring and optimise order engine.",
  );

  const nav = page.getByRole("navigation", { name: "Primary" });
  await nav.getByRole("link", { name: /Themes & Insights/ }).click();
  await expect(page).toHaveURL(/\/analyses\/2026-W48\/themes$/);
  await expect(
    page.getByRole("region", { name: "Theme Distribution & Sentiment Mix" }),
  ).toContainText("574 · 50.0%");

  await nav.getByRole("link", { name: /Review Analytics/ }).click();
  await expect(page.getByRole("region", { name: "Filtered Processed Reviews" })).toContainText(
    "Showing 1–25 of 1,147",
  );

  await nav.getByRole("link", { name: /Weekly Trends/ }).click();
  await expect(page.getByText("W47 Selected")).toBeVisible();
  await expect(page.getByRole("region", { name: /10-Week Breakdown/ })).toContainText(
    "W38 · 14 Sep – 20 Sep",
  );

  await nav.getByRole("link", { name: /Reports & Exports/ }).click();
  await expect(page.getByRole("region", { name: "Weekly Review Note" })).toContainText(
    "Overall health is weak",
  );
});

test("filter combinations survive a reload", async ({ page, request }) => {
  const expected = (
    await (await request.get(`${API}/analytics?week=2026-W45&rating=1&theme=T2`)).json()
  ).data.processed;
  await page.goto("/analyses/2026-W48/analytics");
  await page.getByRole("combobox", { name: "Filter by star rating" }).selectOption("1");
  await page.getByRole("combobox", { name: "Filter by theme" }).selectOption("T2");
  await page.getByRole("combobox", { name: "Filter by week" }).selectOption("2026-W45");
  await expect(page).toHaveURL(/\?week=2026-W45&rating=1&theme=T2$/);
  const count = page.getByText(/processed reviews match these filters/);
  await expect(count).toHaveText(`${expected} processed reviews match these filters.`);
  await page.reload();
  await expect(page.getByRole("combobox", { name: "Filter by theme" })).toHaveValue("T2");
  await expect(page.getByRole("combobox", { name: "Filter by week" })).toHaveValue("2026-W45");
  await expect(count).toHaveText(`${expected} processed reviews match these filters.`);
  // the collected figures can't follow a theme filter: shown as such, never as 0
  await expect(page.getByText("Not applicable to this filter").first()).toBeVisible();
});

test("a chart segment opens its reviews", async ({ page }) => {
  await page.goto("/");
  await page
    .getByRole("group", { name: /for each of the 10 weeks/ })
    .getByRole("link", { name: /^W45:/ })
    .click();
  await expect(page).toHaveURL(/\/analyses\/2026-W48\/analytics\?week=2026-W45#reviews$/);
  await expect(page.getByRole("combobox", { name: "Filter by week" })).toHaveValue("2026-W45");
  const explorer = page.getByRole("region", { name: "Filtered Processed Reviews" });
  await expect(explorer).toContainText("93 processed reviews match");
  await expect(explorer.getByRole("row").nth(1)).toContainText("W45");
});

test("a copied link reopens the same view in a fresh browser", async ({
  page,
  context,
  browser,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/analyses/2026-W48/analytics?rating=1,2&sentiment=negative&sort=helpful");
  await page.getByRole("button", { name: "Copy link" }).click();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toBe(
    "http://localhost:5173/analyses/2026-W48/analytics?rating=1,2&sentiment=negative&sort=helpful",
  );
  const fresh = await browser.newContext();
  const other = await fresh.newPage();
  await other.goto(copied);
  await expect(other.getByRole("combobox", { name: "Filter by star rating" })).toHaveValue(
    "__multi",
  );
  await expect(other.getByRole("combobox", { name: "Filter by sentiment" })).toHaveValue(
    "negative",
  );
  await expect(other.getByRole("combobox", { name: "Sort reviews" })).toHaveValue("helpful");
  await expect(other.locator('input[type="password"]')).toHaveCount(0);
  await fresh.close();
});

test("the note downloads word for word", async ({ page, request }) => {
  await page.goto("/analyses/2026-W48/reports");
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download note (.md)" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("review-pulse-2026-W48.md");
  const saved = await readFile((await download.path()) as string, "utf-8");
  const fromApi = await (await request.get(`${API}/report/export?format=md`)).text();
  expect(saved).toBe(fromApi);
});

test("Reports keeps one export (.md) and locks the MCP delivery behind the token", async ({
  page,
}) => {
  await page.goto("/analyses/2026-W48/reports");
  await expect(page.getByRole("button", { name: "Download note (.md)" })).toBeVisible();
  await expect(page.getByRole("button", { name: /print|pdf|\.txt|\.eml/i })).toHaveCount(0);
  const delivery = page.getByRole("region", { name: "Google Doc & Gmail" });
  await expect(delivery.getByLabel("Operator token")).toBeVisible();
  await expect(delivery.getByRole("button", { name: /append|draft/i })).toHaveCount(0);
});

test("the status reports and the page has no control that changes anything", async ({ page }) => {
  for (const path of [
    "/",
    "/analyses/2026-W48/themes",
    "/analyses/2026-W48/analytics",
    "/analyses/2026-W48/trends",
    "/analyses/2026-W48/reports",
  ]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await expect(
      page.getByRole("button", { name: /run|analy[sz]e|regenerate|send|cancel|restart|deliver/i }),
    ).toHaveCount(0);
    // the only form is the Reports page's operator unlock (MCP delivery needs the token)
    await expect(page.locator("form")).toHaveCount(path.endsWith("/reports") ? 1 : 0);
  }
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Analysis status" })).toContainText(
    "A new analysis runs every Monday at 09:00 IST",
  );
});
