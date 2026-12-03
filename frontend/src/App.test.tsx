/**
 * F1 exit criteria (implementation-plan.md §3.5): the shell renders the latest analysis (W48)
 * with no sign-in, the status shows the next run, an empty database shows the empty state,
 * and errors are readable. Plus: the dashboard only ever sends GET requests.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { renderApp } from "./test/render";
import { API, apiError, fixtures, server } from "./test/server";

const sent: { method: string; url: string; auth: string | null }[] = [];
const record = ({ request }: { request: Request }) => {
  sent.push({
    method: request.method,
    url: request.url,
    auth: request.headers.get("authorization"),
  });
};
beforeEach(() => {
  sent.length = 0;
  server.events.on("request:start", record);
});
afterEach(() => server.events.removeAllListeners());

const location = () => screen.getByTestId("location").textContent;

describe("the shell", () => {
  it("renders the latest analysis with no sign-in", async () => {
    renderApp("/");
    const header = screen.getByRole("banner");
    expect(await within(header).findByText("Groww")).toBeInTheDocument();
    expect(within(header).getByText("com.nextbillion.groww")).toBeInTheDocument();
    // the window chip is also the analysis picker
    expect(await within(header).findByRole("combobox", { name: "Analysis" })).toHaveDisplayValue(
      "W48 · 14 Sep – 22 Nov 2026 (latest)",
    );
    expect(within(header).getByText("Updated 2 Dec 2026, 16:31 IST")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(
      screen.getByText("Executive summary of Groww customer feedback across 10 consecutive weeks."),
    ).toBeInTheDocument();
    // no sign-in of any kind
    expect(screen.queryByText(/sign in|log in|token|password/i)).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
  });

  it("shows the analysis status and the next run, with no Run Analysis control", async () => {
    renderApp("/");
    await screen.findByText("Next analysis Thu 3 Dec, 03:00 IST");
    expect(
      screen.queryByRole("button", { name: /run|analy[sz]e|refresh|regenerate|cancel/i }),
    ).toBeNull();
    expect(screen.getByText(/A new analysis runs every Monday at 09:00 IST/)).toBeInTheDocument();
  });

  it("links every page to the analysis it shows", async () => {
    renderApp("/");
    await screen.findByText("Groww");
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).getByRole("link", { name: /Overview/ })).toHaveAttribute("href", "/");
    expect(within(nav).getByRole("link", { name: /Themes & Insights/ })).toHaveAttribute(
      "href",
      "/analyses/2026-W48/themes",
    );
    expect(within(nav).getByRole("link", { name: /Reports & Exports/ })).toHaveAttribute(
      "href",
      "/analyses/2026-W48/reports",
    );
  });

  it("lists past analyses, marking the latest", async () => {
    renderApp("/analyses/2026-W48/themes");
    const selector = await screen.findByRole("combobox", { name: "Analysis" });
    expect(selector).toHaveDisplayValue("W48 · 14 Sep – 22 Nov 2026 (latest)");
  });

  it("copies a link pinned to the analysis, even from the always-latest page", async () => {
    const user = userEvent.setup();
    renderApp("/");
    await user.click(await screen.findByRole("button", { name: "Copy link" }));
    expect(await navigator.clipboard.readText()).toBe(
      `${window.location.origin}/analyses/2026-W48`,
    );
    expect(screen.getByRole("button", { name: "Link copied" })).toBeInTheDocument();
  });

  it("sends only GET requests, without credentials, to dashboard routes", async () => {
    renderApp("/analyses/2026-W48/analytics?rating=1");
    await screen.findByText(/processed reviews match these filters/);
    expect(sent.length).toBeGreaterThan(0);
    for (const r of sent) {
      expect(r.method).toBe("GET");
      expect(r.auth).toBeNull();
      expect(new URL(r.url).pathname).toMatch(/^\/api\/v1\/(status|analyses)/);
    }
  });
});

describe("states", () => {
  it("shows the empty state before the first analysis", async () => {
    server.use(
      http.get(`${API}/status`, () =>
        HttpResponse.json({
          ...fixtures.status,
          data: { ...fixtures.status.data, latest: null },
        }),
      ),
      http.get(`${API}/analyses`, () =>
        HttpResponse.json({
          ...fixtures.analyses,
          data: [],
          meta: { ...fixtures.analyses.meta, total: 0, total_pages: 0 },
        }),
      ),
    );
    renderApp("/");
    expect(await screen.findByRole("heading", { name: "No analysis yet" })).toBeInTheDocument();
    expect(
      screen.getByText(/The first analysis \(W49\) runs automatically on Thu 3 Dec, 03:00 IST/),
    ).toBeInTheDocument();
    // pages that need an analysis aren't links yet
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).queryByRole("link", { name: /Themes/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy link" })).toBeNull();
  });

  it("shows a readable error with the request ID when the API fails", async () => {
    server.use(
      http.get(`${API}/status`, () =>
        apiError(503, "database_unavailable", "The database can't be opened."),
      ),
    );
    renderApp("/");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The analysis data is temporarily unavailable");
    expect(alert).toHaveTextContent("Request ID req-database_unavailable");
    expect(screen.getByText("Status unavailable")).toBeInTheDocument();
  });

  it("says when the API can't be reached", async () => {
    server.use(http.get(`${API}/status`, () => HttpResponse.error()));
    renderApp("/");
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the Pulsator API");
  });

  it("explains an analysis that doesn't exist", async () => {
    renderApp("/analyses/2026-W40");
    expect(await screen.findByRole("heading", { name: "No W40 analysis" })).toBeInTheDocument();
  });

  it("treats a malformed address as not found", async () => {
    renderApp("/analyses/not-a-week/themes");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });

  it("points a pinned older analysis to the newer one", async () => {
    server.use(
      http.get(`${API}/status`, () =>
        HttpResponse.json({
          ...fixtures.status,
          data: {
            ...fixtures.status.data,
            latest: { run_week: "2026-W49", finalized_at: "2026-12-07T10:00:00Z" },
          },
        }),
      ),
    );
    renderApp("/analyses/2026-W48/themes");
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent(
      "You're viewing the W48 analysis. A newer one, W49, is available.",
    );
    expect(within(note).getByRole("link", { name: /View W49/ })).toHaveAttribute(
      "href",
      "/analyses/2026-W49/themes",
    );
  });
});

describe("Review Analytics filters", () => {
  it("follow the URL and fetch the matching count", async () => {
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/analytics");
    const matching = () => screen.getByText(/processed reviews match these filters/);
    await waitFor(() =>
      expect(matching()).toHaveTextContent("1,147 processed reviews match these filters."),
    );
    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Filter by star rating" }),
      "1",
    );
    expect(location()).toBe("/analyses/2026-W48/analytics?rating=1");
    await waitFor(() =>
      expect(matching()).toHaveTextContent(
        `${fixtures.analyticsRating1.data.processed} processed reviews match these filters.`,
      ),
    );
  });

  it("show the API's refusal of a filter", async () => {
    server.use(
      http.get(`${API}/analyses/2026-W48/analytics`, () =>
        apiError(400, "bad_filter", "theme T7 is not part of this analysis"),
      ),
    );
    renderApp("/analyses/2026-W48/analytics?theme=T7");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("These filters can't be applied");
    expect(alert).toHaveTextContent("theme T7 is not part of this analysis");
  });
});
