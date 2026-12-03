/**
 * Data hooks (TanStack Query). Everything is a GET to a public dashboard route.
 *
 * A finalised analysis never changes (D3), so its data is cached for good. `/status` and the
 * list of analyses change when the schedule finishes a new analysis, so they are polled.
 */
import { QueryClient, useQueries, useQuery } from "@tanstack/react-query";

import type { Filters } from "../lib/filters";
import { toApiQuery } from "../lib/filters";
import type { Sort } from "../lib/links";
import { api } from "./client";
import { ApiError, request } from "./errors";

/** How often the dashboard checks for a newly finished analysis. */
export const STATUS_POLL_MS = 60_000;

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // retry only what may pass on a second try: network errors and 5xx
        retry: (count, error) =>
          count < 2 && error instanceof ApiError && (error.status === 0 || error.status >= 500),
        refetchOnWindowFocus: false,
      },
    },
  });
}

export const queryKeys = {
  status: ["status"] as const,
  analyses: ["analyses"] as const,
  analysis: (week: string) => ["analysis", week] as const,
  themes: (week: string) => ["analysis", week, "themes"] as const,
  analytics: (week: string, filters: Filters) => ["analysis", week, "analytics", filters] as const,
  overview: (week: string) => ["analysis", week, "overview"] as const,
  theme: (week: string, themeId: string) => ["analysis", week, "theme", themeId] as const,
  reviews: (week: string, filters: Filters, sort: Sort, page: number, pageSize: number) =>
    ["analysis", week, "reviews", filters, sort, page, pageSize] as const,
  weeks: (week: string) => ["analysis", week, "weeks"] as const,
  week: (week: string, weekId: string) => ["analysis", week, "week", weekId] as const,
  report: (week: string) => ["analysis", week, "report"] as const,
};

export type NoteFormat = "md" | "txt";

/** Latest analysis, the current week's run and the next scheduled run. Polled. */
export function useStatus() {
  return useQuery({
    queryKey: queryKeys.status,
    queryFn: () => request(() => api.GET("/api/v1/status")),
    select: (body) => body.data,
    refetchInterval: STATUS_POLL_MS,
    refetchOnWindowFocus: true,
  });
}

/** Every finalised analysis, newest first. */
export function useAnalyses() {
  return useQuery({
    queryKey: queryKeys.analyses,
    queryFn: () =>
      request(() => api.GET("/api/v1/analyses", { params: { query: { page_size: 100 } } })),
    select: (body) => body.data,
    staleTime: STATUS_POLL_MS,
  });
}

export function useAnalysis(week: string | undefined) {
  return useQuery({
    queryKey: queryKeys.analysis(week ?? ""),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}", { params: { path: { week: week as string } } }),
      ),
    select: (body) => body.data,
    enabled: Boolean(week),
    staleTime: Infinity,
  });
}

export function useThemes(week: string | undefined) {
  return useQuery({
    queryKey: queryKeys.themes(week ?? ""),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/themes", { params: { path: { week: week as string } } }),
      ),
    select: (body) => body.data,
    enabled: Boolean(week),
    staleTime: Infinity,
  });
}

export function useAnalytics(week: string | undefined, filters: Filters) {
  return useQuery({
    queryKey: queryKeys.analytics(week ?? "", filters),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/analytics", {
          params: { path: { week: week as string }, query: toApiQuery(filters) },
        }),
      ),
    select: (body) => body.data,
    enabled: Boolean(week),
    staleTime: Infinity,
  });
}

/** Everything the Overview shows, in one request. */
export function useOverview(week: string | undefined) {
  return useQuery({
    queryKey: queryKeys.overview(week ?? ""),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/overview", { params: { path: { week: week as string } } }),
      ),
    select: (body) => body.data,
    enabled: Boolean(week),
    staleTime: Infinity,
  });
}

function themeQuery(week: string, themeId: string) {
  return {
    queryKey: queryKeys.theme(week, themeId),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/themes/{theme_id}", {
          params: { path: { week, theme_id: themeId } },
        }),
      ),
    staleTime: Infinity,
  };
}

/** One theme in detail: sentiment, ratings, weekly volume and examples. */
export function useTheme(week: string | undefined, themeId: string | undefined) {
  return useQuery({
    ...themeQuery(week ?? "", themeId ?? ""),
    select: (body) => body.data,
    enabled: Boolean(week && themeId),
  });
}

/** Several themes in detail at once (the Themes page's cards). */
export function useThemeDetails(week: string, themeIds: string[]) {
  return useQueries({
    queries: themeIds.map((id) => ({
      ...themeQuery(week, id),
      select: (body: Awaited<ReturnType<ReturnType<typeof themeQuery>["queryFn"]>>) => body.data,
    })),
  });
}

export const REVIEW_PAGE_SIZE = 25;

/** A page of processed reviews under the filters: the review explorer. */
export function useReviews(
  week: string | undefined,
  filters: Filters,
  sort: Sort,
  page: number,
  pageSize = REVIEW_PAGE_SIZE,
) {
  return useQuery({
    queryKey: queryKeys.reviews(week ?? "", filters, sort, page, pageSize),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/reviews", {
          params: {
            path: { week: week as string },
            query: { ...toApiQuery(filters), sort, page, page_size: pageSize },
          },
        }),
      ),
    enabled: Boolean(week),
    staleTime: Infinity,
    placeholderData: (previous) => previous, // keep the old page on screen while the next loads
  });
}

/** The Weekly Trends table. */
export function useWeeks(week: string | undefined) {
  return useQuery({
    queryKey: queryKeys.weeks(week ?? ""),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/weeks", { params: { path: { week: week as string } } }),
      ),
    select: (body) => body.data,
    enabled: Boolean(week),
    staleTime: Infinity,
  });
}

/** One week of the window in detail. */
export function useWeek(week: string | undefined, weekId: string | undefined) {
  return useQuery({
    queryKey: queryKeys.week(week ?? "", weekId ?? ""),
    queryFn: () =>
      request(() =>
        api.GET("/api/v1/analyses/{week}/weeks/{week_id}", {
          params: { path: { week: week as string, week_id: weekId as string } },
        }),
      ),
    select: (body) => body.data,
    enabled: Boolean(week && weekId),
    staleTime: Infinity,
  });
}

function reportQuery(week: string) {
  return {
    queryKey: queryKeys.report(week),
    queryFn: () =>
      request(() => api.GET("/api/v1/analyses/{week}/report", { params: { path: { week } } })),
    // the Doc can still be delivered after the analysis is finalised
    staleTime: 60_000,
  };
}

/** The note's details and the master Doc. */
export function useReport(week: string | undefined) {
  return useQuery({
    ...reportQuery(week ?? ""),
    select: (body) => body.data,
    enabled: Boolean(week),
  });
}

/** The report of each analysis (the Past analyses table). */
export function useReports(weeks: string[]) {
  return useQueries({
    queries: weeks.map((w) => ({
      ...reportQuery(w),
      select: (body: Awaited<ReturnType<ReturnType<typeof reportQuery>["queryFn"]>>) => body.data,
    })),
  });
}

export interface NoteFile {
  text: string;
  filename: string;
}

/** The validated note as a file, word for word (`/report/export`). */
export async function fetchNote(week: string, format: NoteFormat): Promise<NoteFile> {
  let filename = `review-pulse-${week}.${format}`;
  const text = await request(async () => {
    const result = await api.GET("/api/v1/analyses/{week}/report/export", {
      params: { path: { week }, query: { format } },
      parseAs: "text",
    });
    const disposition = result.response.headers.get("Content-Disposition");
    const name = disposition && /filename="([^"]+)"/.exec(disposition)?.[1];
    if (name) filename = name;
    return result;
  });
  return { text, filename };
}
