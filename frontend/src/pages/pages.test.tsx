/**
 * F2–F6 (implementation-plan.md §3.5) against fixtures recorded from the real W48 API: every
 * page shows the API's data, drill-downs are URLs, missing data is shown as missing, the
 * status only reports, export is word for word, and nothing but GET requests to dashboard
 * routes leaves the page, except the Reports page's MCP delivery once the operator token is in.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { isOperatorPath } from "../api/guard";
import { setOperatorToken } from "../api/operator";
import { renderApp } from "../test/render";
import { API, apiError, fixtures, server, WEEK } from "../test/server";

const location = () => screen.getByTestId("location").textContent;
const W = `${API}/analyses/${WEEK}`;

const sent: { method: string; path: string }[] = [];
const record = ({ request }: { request: Request }) => {
  sent.push({ method: request.method, path: new URL(request.url).pathname });
};
beforeEach(() => {
  sent.length = 0;
  server.events.on("request:start", record);
});
afterEach(() => {
  server.events.removeAllListeners();
  vi.restoreAllMocks();
  setOperatorToken(null);
});

describe("Overview (F2)", () => {
  it("shows the key metrics, both averages and the exclusion reasons", async () => {
    renderApp("/");
    const summary = await screen.findByRole("region", { name: "Analysis summary" });
    expect(within(summary).getByText("10 Weeks")).toBeInTheDocument();
    expect(within(summary).getByText("9,283")).toBeInTheDocument();
    expect(within(summary).getByText("1,147")).toBeInTheDocument();
    expect(within(summary).getByText("8,136")).toBeInTheDocument();
    expect(within(summary).getByText("2.90")).toBeInTheDocument();
    expect(within(summary).getByText(/All collected ratings:/)).toHaveTextContent("4.42 ★");
    expect(within(summary).getByText(/7,670 too short · 243 emoji only/)).toBeInTheDocument();
  });

  it("lists the five themes and Other, each opening its theme page", async () => {
    renderApp("/");
    const themes = await screen.findByRole("region", { name: "Top 5 Themes" });
    const links = within(themes).getAllByRole("link", { name: /reviews|negative|WoW|#/ });
    expect(links.length).toBeGreaterThanOrEqual(6);
    const t2 = within(themes).getByRole("link", { name: /App Performance & Execution/ });
    expect(t2).toHaveAttribute("href", "/analyses/2026-W48/themes/T2");
    expect(t2).toHaveTextContent("184 (16.0%)");
    expect(t2).toHaveTextContent("-0.4 pts WoW");
    const other = within(themes).getByRole("link", { name: /Other.*29% negative/ });
    expect(other).toHaveTextContent("221 specific issues no theme covers");
    expect(other).toHaveTextContent("353 general praise or complaints");
  });

  it("charts the weeks, each a link to that week's reviews, with a data table", async () => {
    renderApp("/");
    const chart = await screen.findByRole("group", { name: /for each of the 10 weeks/ });
    const w38 = within(chart).getByRole("link", { name: /^W38: 997 collected, 143 processed/ });
    expect(w38).toHaveAttribute("href", "/analyses/2026-W48/analytics?week=2026-W38#reviews");
    // text equivalent
    expect(screen.getAllByRole("table").length).toBeGreaterThan(0);
  });

  it("shows featured reviews verbatim, with a link into the explorer", async () => {
    const user = userEvent.setup();
    renderApp("/");
    const best = await screen.findByRole("region", { name: "Best Reviews" });
    const first = fixtures.overview.data.featured.best[0]!.review;
    expect(within(best).getByText(first.text)).toBeInTheDocument();
    const links = within(best).getAllByRole("link", { name: "View in explorer" });
    expect(links[0]).toHaveAttribute(
      "href",
      `/analyses/2026-W48/analytics?week=${first.week_id}&rating=5&theme=${first.theme_id}&sentiment=positive&sort=helpful&review=${first.review_id}#reviews`,
    );
    expect(within(best).getAllByRole("blockquote")).toHaveLength(2);
    await user.click(within(best).getByRole("button", { name: "Show 3 more" }));
    expect(within(best).getAllByRole("blockquote")).toHaveLength(5);
  });

  it("shows the three actions with their evidence, and the note with its Doc", async () => {
    renderApp("/");
    const recs = await screen.findByRole("region", { name: "Key Recommendations" });
    for (const a of fixtures.overview.data.actions) {
      expect(within(recs).getByText(a.title)).toBeInTheDocument();
    }
    expect(within(recs).getByText(/184 reviews · 16.0% · 98.9% negative · avg 1.73 ★/));
    expect(within(recs).getByRole("link", { name: "View the 184 reviews" })).toHaveAttribute(
      "href",
      "/analyses/2026-W48/analytics?theme=T2&sort=helpful#reviews",
    );
    const note = screen.getByRole("region", { name: "Weekly note" });
    expect(within(note).getByRole("link", { name: /Open Google Doc/ })).toHaveAttribute(
      "href",
      fixtures.report.data.doc.url,
    );
  });

  it("shows the analysis status as a report only, with no control", async () => {
    renderApp("/");
    const panel = await screen.findByRole("region", { name: "Analysis status" });
    expect(panel).toHaveTextContent("Next analysis Thu 3 Dec, 03:00 IST");
    expect(panel).toHaveTextContent("W48 · 2 Dec 2026, 16:31 IST");
    expect(panel).toHaveTextContent("A new analysis runs every Monday at 09:00 IST");
    expect(within(panel).queryByRole("button")).toBeNull();
    expect(within(panel).queryByRole("link")).toBeNull();
  });
});

describe("Analysis status panel (F5): every state of GET /status", () => {
  const states = [
    ["scheduled", {}, "Next analysis"],
    ["running", { stage: "classifying", progress: { labelled: 412, total: 1103 } }, "412 / 1,103"],
    ["waiting", { stage: "classifying", resumes_at: "2026-12-03T06:30:00Z" }, "W49 paused"],
    ["completed", {}, "Next analysis"],
    ["needs_attention", {}, "W49 analysis delayed"],
    ["missed", {}, "W49 analysis didn't run"],
    ["stalled", {}, "W49 analysis didn't finish"],
  ] as const;

  it.each(states)("%s", async (state, extra, text) => {
    server.use(
      http.get(`${API}/status`, () =>
        HttpResponse.json({
          ...fixtures.status,
          data: {
            ...fixtures.status.data,
            current: {
              ...fixtures.status.data.current,
              state,
              started_at: state === "scheduled" ? null : "2026-11-30T03:30:04Z",
              ...extra,
            },
          },
        }),
      ),
    );
    renderApp("/");
    const panel = await screen.findByRole("region", { name: "Analysis status" });
    expect(panel).toHaveTextContent(text);
    expect(within(panel).queryByRole("button")).toBeNull();
    if (state === "running") {
      expect(within(panel).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "412");
    }
  });
});

describe("Themes & Insights (F3)", () => {
  it("shows every theme and Other, the first one expanded", async () => {
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/themes");
    await screen.findByRole("region", { name: "Theme Distribution & Sentiment Mix" });
    const toggles = screen.getAllByRole("button", { expanded: true });
    expect(toggles[0]).toHaveTextContent("App Performance & Execution");
    const other = screen.getByRole("button", { name: /Other.*29% Negative/ });
    expect(other).toHaveAttribute("aria-expanded", "false");
    await user.click(other);
    expect(other).toHaveAttribute("aria-expanded", "true");
  });

  it("links each sentiment segment to its reviews", async () => {
    renderApp("/analyses/2026-W48/themes");
    const seg = await screen.findByRole("link", {
      name: "App Performance & Execution, Negative: 182 reviews. Open them.",
    });
    expect(seg).toHaveAttribute(
      "href",
      "/analyses/2026-W48/analytics?theme=T2&sentiment=negative#reviews",
    );
  });

  it("shows a theme's detail and all its reviews", async () => {
    renderApp("/analyses/2026-W48/themes/T2");
    expect(
      await screen.findByRole("heading", { name: "App Performance & Execution", level: 2 }),
    ).toBeInTheDocument();
    expect(screen.getByText("98.9%")).toBeInTheDocument();
    expect(screen.getByText("crashes")).toBeInTheDocument();
    expect(screen.getByText("No positive review in this theme.")).toBeInTheDocument();
    const explorer = screen.getByRole("region", { name: /All 184 reviews/ });
    await within(explorer).findByText("Showing 1–25 of 1,147");
    await waitFor(() => expect(sent.some((r) => r.path.endsWith("/reviews"))).toBe(true));
  });

  it("explains Other", async () => {
    renderApp("/analyses/2026-W48/themes/OTHER");
    expect(
      await screen.findByText(/Other combines 221 reviews about specific issues/),
    ).toBeInTheDocument();
  });

  it("explains a theme that isn't in the analysis", async () => {
    renderApp("/analyses/2026-W48/themes/T9");
    expect(await screen.findByRole("heading", { name: "No theme T9" })).toBeInTheDocument();
  });
});

describe("Review Analytics and the review explorer (F3, F4)", () => {
  it("drills down from a chart into the URL, and a second click clears it", async () => {
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/analytics");
    await user.click(await screen.findByRole("link", { name: "1 ★ 491. Show only these." }));
    expect(location()).toBe("/analyses/2026-W48/analytics?rating=1");
    await user.click(await screen.findByRole("link", { name: /^1 ★ .* Remove this filter\.$/ }));
    expect(location()).toBe("/analyses/2026-W48/analytics");
  });

  it("shows 'Not applicable to this filter' for collected figures under a theme filter", async () => {
    renderApp("/analyses/2026-W48/analytics?theme=T2");
    const funnel = (await screen.findByText("Processed vs Excluded")).closest(
      "div",
    )!.parentElement!;
    expect(within(funnel).getAllByText("Not applicable to this filter").length).toBeGreaterThan(1);
    expect(within(funnel).queryByText("0")).toBeNull();
  });

  it("sorts and pages through the reviews in the URL", async () => {
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/analytics");
    const explorer = await screen.findByRole("region", { name: "Filtered Processed Reviews" });
    await within(explorer).findByText("Showing 1–25 of 1,147");
    await user.selectOptions(
      within(explorer).getByRole("combobox", { name: "Sort reviews" }),
      "helpful",
    );
    expect(location()).toBe("/analyses/2026-W48/analytics?sort=helpful");
    await user.click(within(explorer).getByRole("button", { name: /Next/ }));
    expect(location()).toBe("/analyses/2026-W48/analytics?sort=helpful&page=2");
    await waitFor(() => expect(sent.some((r) => r.path.endsWith("/reviews"))).toBe(true));
  });

  it("shows review text verbatim and highlights a linked review", async () => {
    const r = fixtures.reviews.data[1]!;
    renderApp(`/analyses/2026-W48/analytics?review=${r.review_id}`);
    const row = await screen.findByRole("row", { current: true });
    expect(row).toHaveTextContent(r.text);
  });

  it("expands a long review with Show more, never cutting it", async () => {
    const long = `${"A long review that keeps going. ".repeat(12)}The end.`;
    server.use(
      http.get(`${W}/reviews`, () =>
        HttpResponse.json({
          ...fixtures.reviews,
          data: [{ ...fixtures.reviews.data[0], text: long }],
          meta: { ...fixtures.reviews.meta, total: 1, total_pages: 1 },
        }),
      ),
    );
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/analytics");
    const text = await screen.findByText(long);
    expect(text).toHaveClass("line-clamp-4");
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(text).not.toHaveClass("line-clamp-4");
    expect(text.textContent).toBe(long);
  });

  it("says when an old analysis's reviews have been purged", async () => {
    server.use(http.get(`${W}/reviews`, () => apiError(410, "reviews_purged", "past retention")));
    renderApp("/analyses/2026-W48/analytics");
    expect(
      await screen.findByRole("heading", { name: "Reviews purged after 12 weeks" }),
    ).toBeInTheDocument();
  });
});

describe("Weekly Trends (F4)", () => {
  it("lists every week, newest first, with the latest selected", async () => {
    renderApp("/analyses/2026-W48/trends");
    const table = await screen.findByRole("region", { name: /10-Week Breakdown/ });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(10);
    expect(rows[0]).toHaveTextContent("W47 · 16 Nov – 22 Nov");
    expect(rows[0]).toHaveTextContent("2.91 ★");
    expect(rows[0]).toHaveTextContent("4.49 ★");
    expect(rows[9]).toHaveTextContent("No previous week to compare");
    expect(screen.getByText("W47 Selected")).toBeInTheDocument();
    expect(screen.getByText(/Lowest W45 \(2.66★\)/)).toBeInTheDocument();
  });

  it("selects a week through the URL and shows its detail", async () => {
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/trends");
    const table = await screen.findByRole("region", { name: /10-Week Breakdown/ });
    await user.click(within(table).getByRole("link", { name: /^W43/ }));
    expect(location()).toBe("/analyses/2026-W48/trends/2026-W43");
    expect(await screen.findByText("W43 Selected")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "W43 in detail" })).toBeInTheDocument();
  });

  it("shows the API's verdicts: significant, not significant, not enough data", async () => {
    renderApp("/analyses/2026-W48/trends/2026-W47");
    const changes = await screen.findByRole("region", { name: "Theme changes vs the week before" });
    expect(within(changes).getAllByText("Not significant").length).toBeGreaterThan(0);
    expect(within(changes).getByText("Not enough data")).toBeInTheDocument();
  });

  it("explains a week that isn't in the analysis", async () => {
    renderApp("/analyses/2026-W48/trends/2026-W30");
    expect(await screen.findByRole("heading", { name: "No week 2026-W30" })).toBeInTheDocument();
  });
});

describe("Reports & Exports (F5, F6)", () => {
  it("shows the note and opens the Doc only when it has the week; delivery is locked", async () => {
    renderApp("/analyses/2026-W48/reports");
    const card = await screen.findByRole("region", { name: "Weekly Review Note" });
    expect(card).toHaveTextContent(fixtures.report.data.note.summary_line);
    expect(within(card).getByRole("link", { name: /Open Google Doc/ })).toHaveAttribute(
      "href",
      fixtures.report.data.doc.url,
    );
    const delivery = screen.getByRole("region", { name: "Google Doc & Gmail" });
    expect(within(delivery).getByLabelText("Operator token")).toHaveAttribute("type", "password");
    expect(screen.queryByRole("button", { name: /regenerate|send|draft|append/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /print|pdf|\.txt/i })).toBeNull();
  });

  it("says 'Doc not available yet' when the Doc doesn't have the week", async () => {
    server.use(
      http.get(`${W}/report`, () =>
        HttpResponse.json({
          ...fixtures.report,
          data: {
            ...fixtures.report.data,
            doc: { status: "failed", url: null, appended_at: null },
          },
        }),
      ),
    );
    renderApp("/analyses/2026-W48/reports");
    const card = await screen.findByRole("region", { name: "Weekly Review Note" });
    await waitFor(() => expect(card).toHaveTextContent("Doc not available yet"));
    expect(within(card).queryByRole("link", { name: /Open Google Doc/ })).toBeNull();
  });

  it("downloads the note word for word", async () => {
    const blobs: Blob[] = [];
    vi.spyOn(URL, "createObjectURL").mockImplementation((b) => {
      blobs.push(b as Blob);
      return "blob:note";
    });
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const clicks: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this.download);
    });
    const user = userEvent.setup();
    renderApp("/analyses/2026-W48/reports");
    await user.click(await screen.findByRole("button", { name: "Download note (.md)" }));
    await screen.findByText("Downloaded review-pulse-2026-W48.md");
    expect(clicks).toEqual(["review-pulse-2026-W48.md"]);
    expect(await blobs[0]!.text()).toBe(fixtures.note);
  });

  describe("delivery through the MCP server (operator token)", () => {
    const TOKEN = "operator-token-for-tests-0123456789";
    const writes: { method: string; path: string; auth: string | null; body: unknown }[] = [];
    let doc: "not_requested" | "pending" | "generated" = "not_requested";
    let email: "not_requested" | "pending" | "drafted" = "not_requested";
    const delivery = () => ({
      data: {
        run_week: WEEK,
        note: fixtures.report.data.note,
        doc: {
          status: doc,
          url: doc === "generated" ? fixtures.report.data.doc.url : null,
          appended_at: doc === "generated" ? fixtures.report.data.doc.appended_at : null,
        },
        email: { status: email, draft_id: email === "drafted" ? "r-draft1" : null },
        updated_at: null,
      },
      meta: fixtures.report.meta,
    });
    const job = (kind: string) => ({
      data: {
        job_id: "0123456789abcdef",
        kind,
        run_week: WEEK,
        status: "queued",
        stage: null,
        progress: { labelled: null, total: null, resumes: 0 },
        attempt: 0,
        cancel_requested: false,
        next_attempt_at: null,
        requested_at: "2026-12-03T10:00:00Z",
        started_at: null,
        heartbeat_at: null,
        finished_at: null,
        error: null,
      },
      meta: fixtures.report.meta,
    });
    const authed = (request: Request) => request.headers.get("Authorization") === `Bearer ${TOKEN}`;

    beforeEach(() => {
      writes.length = 0;
      doc = "not_requested";
      email = "not_requested";
      server.use(
        http.get(`${W}/report/delivery`, ({ request }) =>
          authed(request)
            ? HttpResponse.json(delivery())
            : apiError(401, "unauthorized", "Missing or invalid admin token."),
        ),
        http.post(`${W}/report/doc`, async ({ request }) => {
          writes.push({
            method: "POST",
            path: "doc",
            auth: request.headers.get("Authorization"),
            body: null,
          });
          doc = "generated"; // the worker finished by the next poll
          return HttpResponse.json(job("report_doc"), { status: 202 });
        }),
        http.post(`${W}/report/draft`, async ({ request }) => {
          writes.push({
            method: "POST",
            path: "draft",
            auth: request.headers.get("Authorization"),
            body: await request.json(),
          });
          email = "drafted";
          return HttpResponse.json(job("report_draft"), { status: 202 });
        }),
      );
    });

    const unlock = async (user: ReturnType<typeof userEvent.setup>, token = TOKEN) => {
      const card = await screen.findByRole("region", { name: "Google Doc & Gmail" });
      await user.type(within(card).getByLabelText("Operator token"), token);
      await user.click(within(card).getByRole("button", { name: "Unlock" }));
      return card;
    };

    it("refuses a wrong token and stays locked", async () => {
      const user = userEvent.setup();
      renderApp("/analyses/2026-W48/reports");
      const card = await unlock(user, "wrong");
      expect(await within(card).findByRole("alert")).toHaveTextContent("That token was refused.");
      expect(within(card).queryByRole("button", { name: /Append to Google Doc/ })).toBeNull();
    });

    it("appends the week to the Google Doc, then drafts to the typed recipients", async () => {
      const user = userEvent.setup();
      renderApp("/analyses/2026-W48/reports");
      const card = await unlock(user);
      const draftButton = await within(card).findByRole("button", { name: "Create Gmail draft" });
      expect(draftButton).toBeDisabled(); // the draft links to the Doc: append first
      expect(card).toHaveTextContent("Append the week to the Google Doc first");

      await user.click(within(card).getByRole("button", { name: /Append to Google Doc/ }));
      await within(card).findByText("Doc append queued");
      expect(await within(card).findByRole("link", { name: /Open Google Doc/ })).toHaveAttribute(
        "href",
        fixtures.report.data.doc.url,
      );

      await user.type(within(card).getByLabelText("To"), "pm@example.com, lead@example.com");
      await user.click(within(card).getByRole("button", { name: "Create Gmail draft" }));
      await within(card).findByText("Draft to pm@example.com, lead@example.com queued");
      expect(await within(card).findByRole("link", { name: /Open Gmail drafts/ })).toBeVisible();

      expect(writes).toEqual([
        { method: "POST", path: "doc", auth: `Bearer ${TOKEN}`, body: null },
        {
          method: "POST",
          path: "draft",
          auth: `Bearer ${TOKEN}`,
          body: { to: "pm@example.com, lead@example.com" },
        },
      ]);
      // the token reaches only the three delivery routes
      for (const r of sent.filter((x) => isOperatorPath(x.path))) {
        expect(r.path).toMatch(/\/report\/(delivery|doc|draft)$/);
      }
    });

    it("checks the recipients before drafting", async () => {
      doc = "generated";
      const user = userEvent.setup();
      renderApp("/analyses/2026-W48/reports");
      const card = await unlock(user);
      const to = await within(card).findByLabelText("To");
      await user.type(to, "pm@example.com, not-an-email");
      await user.tab();
      expect(card).toHaveTextContent('"not-an-email" isn\'t an email address.');
      expect(within(card).getByRole("button", { name: "Create Gmail draft" })).toBeDisabled();
      expect(writes).toEqual([]);
    });

    it("locks again and forgets the token", async () => {
      const user = userEvent.setup();
      renderApp("/analyses/2026-W48/reports");
      const card = await unlock(user);
      await user.click(await within(card).findByRole("button", { name: "Lock" }));
      expect(within(card).getByLabelText("Operator token")).toHaveValue("");
      expect(sessionStorage.getItem("pulsator.operatorToken")).toBeNull();
    });
  });

  it("lists past analyses with their Doc and a View link", async () => {
    renderApp("/analyses/2026-W48/reports");
    const past = await screen.findByRole("region", { name: "Past analyses" });
    const row = (await within(past).findAllByRole("row"))[1]!;
    expect(row).toHaveTextContent("W48");
    expect(row).toHaveTextContent("Latest");
    expect(row).toHaveTextContent("14 Sep – 22 Nov 2026");
    expect(row).toHaveTextContent("Viewing");
    expect(await within(row).findByRole("link", { name: /Open Google Doc/ })).toBeInTheDocument();
  });
});

describe("read-only on every page", () => {
  it.each([
    "/",
    "/analyses/2026-W48/themes",
    "/analyses/2026-W48/themes/T2",
    "/analyses/2026-W48/analytics?rating=1",
    "/analyses/2026-W48/trends/2026-W45",
    "/analyses/2026-W48/reports",
  ])("%s sends only GETs to dashboard routes", async (path) => {
    renderApp(path);
    await screen.findAllByRole("heading", { level: 1 });
    await waitFor(() => expect(sent.length).toBeGreaterThan(2));
    for (const r of sent) {
      expect(r.method).toBe("GET");
      expect(isOperatorPath(r.path)).toBe(false);
    }
  });
});
