/**
 * MSW handlers serving fixtures recorded from the real W48 API
 * (scripts/record_fixtures.py; review text is replaced by placeholders there).
 * Unhandled requests fail the test.
 */
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

import analyses from "./fixtures/analyses.json";
import analysis from "./fixtures/analysis.json";
import analytics from "./fixtures/analytics.json";
import analyticsRating1 from "./fixtures/analytics-rating-1.json";
import analyticsThemeT2 from "./fixtures/analytics-theme-T2.json";
import email from "./fixtures/email.json";
import note from "./fixtures/note.md?raw";
import overview from "./fixtures/overview.json";
import report from "./fixtures/report.json";
import reviews from "./fixtures/reviews.json";
import status from "./fixtures/status.json";
import themeOther from "./fixtures/theme-OTHER.json";
import themeT2 from "./fixtures/theme-T2.json";
import themes from "./fixtures/themes.json";
import weekW47 from "./fixtures/week-W47.json";
import weeks from "./fixtures/weeks.json";

export const API = "http://api.test/api/v1";
export const WEEK = "2026-W48";
export const fixtures = {
  status,
  analyses,
  analysis,
  analytics,
  analyticsRating1,
  analyticsThemeT2,
  overview,
  themes,
  themeT2,
  themeOther,
  reviews,
  weeks,
  weekW47,
  report,
  email,
  note,
};

export function apiError(status: number, code: string, message: string) {
  const requestId = `req-${code}`;
  return HttpResponse.json(
    { error: { code, message, details: null, request_id: requestId } },
    { status, headers: { "X-Request-ID": requestId } },
  );
}

/** A theme detail for any theme of the fixture: T2 and OTHER as recorded, the rest from T2. */
function themeDetail(themeId: string) {
  if (themeId === "OTHER") return themeOther;
  if (themeId === "T2") return themeT2;
  const info = themes.data.find((t) => t.theme_id === themeId);
  if (!info) return null;
  return { ...themeT2, data: { ...themeT2.data, theme: info } };
}

const W = `${API}/analyses/${WEEK}`;

export const handlers = [
  http.get(`${API}/status`, () => HttpResponse.json(status)),
  http.get(`${API}/analyses`, () => HttpResponse.json(analyses)),
  http.get(`${API}/analyses/:week`, ({ params }) =>
    params.week === WEEK
      ? HttpResponse.json(analysis)
      : apiError(404, "not_found", `no finalised analysis ${String(params.week)}`),
  ),
  http.get(`${W}/overview`, () => HttpResponse.json(overview)),
  http.get(`${W}/themes`, () => HttpResponse.json(themes)),
  http.get(`${W}/themes/:themeId`, ({ params }) => {
    const body = themeDetail(String(params.themeId));
    return body
      ? HttpResponse.json(body)
      : apiError(404, "not_found", `theme ${String(params.themeId)} not found`);
  }),
  http.get(`${W}/analytics`, ({ request }) => {
    const q = new URL(request.url).searchParams;
    if (q.get("rating") === "1") return HttpResponse.json(analyticsRating1);
    if (q.get("theme") === "T2") return HttpResponse.json(analyticsThemeT2);
    return HttpResponse.json(analytics);
  }),
  http.get(`${W}/reviews`, ({ request }) => {
    const q = new URL(request.url).searchParams;
    const page = Number(q.get("page") ?? 1);
    return HttpResponse.json({
      ...reviews,
      meta: { ...reviews.meta, page, sort: q.get("sort") ?? "newest" },
    });
  }),
  http.get(`${W}/weeks`, () => HttpResponse.json(weeks)),
  http.get(`${W}/weeks/:weekId`, ({ params }) =>
    params.weekId === "2026-W47"
      ? HttpResponse.json(weekW47)
      : weeks.data.weeks.some((w) => w.week_id === params.weekId)
        ? HttpResponse.json({
            ...weekW47,
            data: {
              ...weekW47.data,
              week: weeks.data.weeks.find((w) => w.week_id === params.weekId),
            },
          })
        : apiError(404, "not_found", `${String(params.weekId)} is not a week of ${WEEK}`),
  ),
  http.get(`${W}/report`, () => HttpResponse.json(report)),
  http.get(`${W}/report/email`, () => HttpResponse.json(email)),
  http.get(`${W}/report/export`, ({ request }) => {
    const format = new URL(request.url).searchParams.get("format") ?? "md";
    return new HttpResponse(note, {
      headers: {
        "Content-Type": format === "md" ? "text/markdown; charset=utf-8" : "text/plain",
        "Content-Disposition": `attachment; filename="review-pulse-${WEEK}.${format}"`,
      },
    });
  }),
];

export const server = setupServer(...handlers);
