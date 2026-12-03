/**
 * Links into the review explorer (Review Analytics) with a segment's filters: every chart
 * drill-down goes through here, so a drill-down is also a shareable URL.
 */
import type { Schemas } from "../api/client";
import { analysisPath } from "../shell/selection";
import { type Filters, NO_FILTERS, type Sentiment, withFilters } from "./filters";

/** The explorer's own URL parameters (besides the filters). */
export const SORTS = ["newest", "oldest", "rating_desc", "rating_asc", "helpful"] as const;
export type Sort = (typeof SORTS)[number];

export const SORT_LABELS: Record<Sort, string> = {
  newest: "Newest first",
  oldest: "Oldest first",
  rating_desc: "Highest rating first",
  rating_asc: "Lowest rating first",
  helpful: "Most helpful first",
};

export const EXPLORER_ID = "reviews";

export function explorerPath(
  week: string,
  filters: Partial<Filters> = {},
  extra: { sort?: Sort; review?: string } = {},
): string {
  const params = withFilters(new URLSearchParams(), { ...NO_FILTERS, ...filters });
  if (extra.sort) params.set("sort", extra.sort);
  if (extra.review) params.set("review", extra.review);
  const query = params.toString();
  return `${analysisPath(week, "/analytics")}${query ? `?${query}` : ""}#${EXPLORER_ID}`;
}

/** A review's theme as a filter: GENERIC reviews are part of Other (`theme=OTHER`). */
export function themeFilter(themeId: string | null): string[] {
  if (!themeId) return [];
  return [themeId === "GENERIC" ? "OTHER" : themeId];
}

/** The review explorer, narrowed to this review's segment, with the review highlighted. */
export function reviewExplorerPath(runWeek: string, r: Schemas["ReviewOut"]): string {
  return explorerPath(
    runWeek,
    {
      weeks: [r.week_id],
      ratings: [r.rating],
      themes: themeFilter(r.theme_id),
      sentiments: r.sentiment ? [r.sentiment as Sentiment] : [],
    },
    { sort: "helpful", review: r.review_id },
  );
}
