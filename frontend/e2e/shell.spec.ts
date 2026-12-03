/**
 * F1 exit criteria in a real browser, against the real API and W48 data: the shell renders
 * the latest analysis with no sign-in, the status shows the schedule, filters live in the
 * URL, and the browser only ever sends GET requests to dashboard routes.
 */
import { expect, type Page, test } from "@playwright/test";

const API = "http://localhost:8000/api/v1";
const OPERATOR =
  /analysis-jobs|share-links|report\/(delivery|doc|draft)$|\/api\/v1\/reports$|\/api\/v1\/share\//;

function recordApiCalls(page: Page) {
  const calls: { method: string; path: string; auth: string | undefined }[] = [];
  page.on("request", (r) => {
    if (r.url().startsWith(API)) {
      calls.push({
        method: r.method(),
        path: new URL(r.url()).pathname,
        auth: r.headers()["authorization"],
      });
    }
  });
  return calls;
}

test("the latest analysis opens with no sign-in, read-only", async ({ page }) => {
  const calls = recordApiCalls(page);
  await page.goto("/");

  const header = page.getByRole("banner");
  await expect(header.getByText("Groww", { exact: true })).toBeVisible();
  await expect(header.getByRole("combobox", { name: "Analysis" })).toHaveValue("2026-W48");
  await expect(
    header.getByRole("option", { name: "W48 · 14 Sep – 22 Nov 2026 (latest)" }),
  ).toBeAttached();
  await expect(header.getByText(/^Updated \d+ \w+ 2026, \d\d:\d\d IST$/)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();

  // the status replaces Run Analysis: it reports, with no control
  const status = header.getByRole("status");
  await expect(status).toBeVisible();
  await expect(status.locator("button, a, select, input")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /run|analy[sz]e|regenerate/i })).toHaveCount(0);
  await expect(page.locator('input[type="password"]')).toHaveCount(0);

  expect(calls.length).toBeGreaterThan(0);
  for (const c of calls) {
    expect(c.method).toBe("GET");
    expect(c.auth).toBeUndefined();
    expect(c.path).not.toMatch(OPERATOR);
  }
});

test("filters live in the URL and survive a reload", async ({ page }) => {
  const calls = recordApiCalls(page);
  await page.goto("/");
  await page
    .getByRole("navigation", { name: "Primary" })
    .getByRole("link", { name: /Review Analytics/ })
    .click();
  await expect(page).toHaveURL(/\/analyses\/2026-W48\/analytics$/);
  await expect(page.getByText(/processed reviews match these filters/)).toHaveText(
    "1,147 processed reviews match these filters.",
  );

  await page.getByRole("combobox", { name: "Filter by star rating" }).selectOption("1");
  await expect(page).toHaveURL(/\/analyses\/2026-W48\/analytics\?rating=1$/);
  const count = page.locator("p", { hasText: "processed reviews match these filters" });
  await expect(count).not.toContainText("1,147");

  await page.reload();
  await expect(page.getByRole("combobox", { name: "Filter by star rating" })).toHaveValue("1");
  await expect(count).not.toContainText("1,147");
  for (const c of calls) expect(c.method).toBe("GET");
});

test("copy link pins the analysis", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await page.getByRole("button", { name: "Copy link" }).click();
  await expect(page.getByRole("button", { name: "Link copied" })).toBeVisible();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toBe("http://localhost:5173/analyses/2026-W48");
});

test("an unknown analysis and a bad address are explained", async ({ page }) => {
  await page.goto("/analyses/2026-W40");
  await expect(page.getByRole("heading", { name: "No W40 analysis" })).toBeVisible();
  await page.goto("/somewhere/else");
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
});
