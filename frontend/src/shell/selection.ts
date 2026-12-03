import { useLocation, useParams } from "react-router";

import { useStatus } from "../api/queries";

export const WEEK_PATTERN = /^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$/;

/**
 * Which analysis is shown. `/analyses/:week/...` pins one; `/` follows the latest finalised
 * analysis, from `/status` (polled), so it moves on by itself when a new one is finalised.
 */
export function useSelection() {
  const { week } = useParams();
  const status = useStatus();
  const latest = status.data?.latest?.run_week ?? null;
  return {
    week: week ?? latest ?? undefined,
    pinned: Boolean(week),
    latest,
    status,
  };
}

/** The page part of the path: "/analyses/2026-W48/themes/T2" -> "/themes/T2"; "/" -> "". */
export function subPath(pathname: string): string {
  const m = /^\/analyses\/[^/]+(\/.*)?$/.exec(pathname);
  return m?.[1]?.replace(/\/+$/, "") ?? "";
}

/** The current page of the location, for building links to other analyses. */
export function useSubPath(): string {
  return subPath(useLocation().pathname);
}

/** Path of a page of an analysis. */
export function analysisPath(week: string, sub = ""): string {
  return `/analyses/${week}${sub}`;
}

/**
 * The link to this view, pinned to its analysis: `/` (always the latest) becomes
 * `/analyses/<week>`, so whoever opens it sees the same analysis even after newer ones run.
 */
export function shareUrl(origin: string, pathname: string, search: string, week: string): string {
  const path = pathname === "/" ? analysisPath(week) : pathname;
  return `${origin}${path}${search}`;
}
