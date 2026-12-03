/**
 * Review filters, kept in the URL so a copied link reopens the same view
 * (implementation-plan.md §3.4). Same parameters as the API's /analytics and /reviews:
 * `week` (comma list), `from`/`to` (IST days), `rating`, `theme`, `sentiment`.
 * Malformed values are dropped, and `week` wins over `from`/`to` (the API refuses both).
 */

export type Sentiment = "positive" | "neutral" | "negative";
export const SENTIMENTS: readonly Sentiment[] = ["positive", "neutral", "negative"];

export interface Filters {
  weeks: string[];
  from: string | null;
  to: string | null;
  ratings: number[];
  themes: string[];
  sentiments: Sentiment[];
}

export const NO_FILTERS: Filters = {
  weeks: [],
  from: null,
  to: null,
  ratings: [],
  themes: [],
  sentiments: [],
};

/** The URL parameters that filters own; anything else in the URL is left alone. */
export const FILTER_PARAMS = ["week", "from", "to", "rating", "theme", "sentiment"] as const;

const WEEK_RE = /^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const THEME_RE = /^(T[1-9]|OTHER)$/;

function list(params: URLSearchParams, key: string): string[] {
  return params
    .getAll(key)
    .flatMap((v) => v.split(","))
    .map((v) => v.trim())
    .filter(Boolean);
}

function unique<T>(values: T[]): T[] {
  return [...new Set(values)];
}

function validDate(value: string | null): string | null {
  if (!value || !DATE_RE.test(value)) return null;
  const d = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().startsWith(value) ? value : null;
}

export function parseFilters(params: URLSearchParams): Filters {
  const weeks = unique(list(params, "week").filter((w) => WEEK_RE.test(w))).sort();
  let from = weeks.length ? null : validDate(params.get("from"));
  let to = weeks.length ? null : validDate(params.get("to"));
  if (from && to && from > to) [from, to] = [null, null];
  return {
    weeks,
    from,
    to,
    ratings: unique(
      list(params, "rating")
        .filter((r) => /^[1-5]$/.test(r))
        .map(Number),
    ).sort(),
    themes: unique(list(params, "theme").filter((t) => THEME_RE.test(t))),
    sentiments: unique(
      list(params, "sentiment").filter((s): s is Sentiment =>
        (SENTIMENTS as readonly string[]).includes(s),
      ),
    ),
  };
}

/** `params` with the filter parameters replaced by `filters` (empty ones removed). */
export function withFilters(params: URLSearchParams, filters: Filters): URLSearchParams {
  const next = new URLSearchParams(params);
  for (const key of FILTER_PARAMS) next.delete(key);
  const set = (key: string, values: (string | number)[]) => {
    if (values.length) next.set(key, values.join(","));
  };
  set("week", filters.weeks);
  if (!filters.weeks.length) {
    if (filters.from) next.set("from", filters.from);
    if (filters.to) next.set("to", filters.to);
  }
  set("rating", filters.ratings);
  set("theme", filters.themes);
  set("sentiment", filters.sentiments);
  return next;
}

export function hasFilters(filters: Filters): boolean {
  return Boolean(
    filters.weeks.length ||
    filters.from ||
    filters.to ||
    filters.ratings.length ||
    filters.themes.length ||
    filters.sentiments.length,
  );
}

/** The query of /analytics and /reviews. */
export interface FilterQuery {
  week?: string[];
  from?: string;
  to?: string;
  rating?: string;
  theme?: string;
  sentiment?: string;
}

export function toApiQuery(filters: Filters): FilterQuery {
  const q: FilterQuery = {};
  if (filters.weeks.length) q.week = filters.weeks;
  if (filters.from) q.from = filters.from;
  if (filters.to) q.to = filters.to;
  if (filters.ratings.length) q.rating = filters.ratings.join(",");
  if (filters.themes.length) q.theme = filters.themes.join(",");
  if (filters.sentiments.length) q.sentiment = filters.sentiments.join(",");
  return q;
}
