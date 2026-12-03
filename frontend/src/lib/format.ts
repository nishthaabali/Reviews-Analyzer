/**
 * Formatting only: the API does every calculation (implementation-plan.md §3.1). Instants
 * are shown in IST, calendar dates exactly as given, shares as percentages, ratings to 2 dp.
 * `null` is never formatted here: callers show <Unavailable> with the API's reason instead.
 */

export const TIME_ZONE = "Asia/Kolkata";
const LOCALE = "en-GB";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** A calendar date (`YYYY-MM-DD`, already an IST day): "14 Sep 2026". Never shifted. */
export function formatDate(day: string, { year = true }: { year?: boolean } = {}): string {
  const [y, m, d] = day.split("-").map(Number);
  if (!y || !m || !d) return day;
  return `${d} ${MONTHS[m - 1]}${year ? ` ${y}` : ""}`;
}

/** Two calendar dates: "14 Sep – 22 Nov 2026", or "28 Dec 2026 – 3 Jan 2027" across years. */
export function formatDateRange(start: string, end: string): string {
  const sameYear = start.slice(0, 4) === end.slice(0, 4);
  return `${formatDate(start, { year: !sameYear })} – ${formatDate(end)}`;
}

function istParts(iso: string): Record<string, string> {
  const parts = new Intl.DateTimeFormat(LOCALE, {
    timeZone: TIME_ZONE,
    weekday: "short",
    day: "numeric",
    month: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(iso));
  const out: Record<string, string> = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  // en-GB writes September "Sept"; the dashboard uses the same 3-letter months everywhere
  out.month = MONTHS[Number(out.month) - 1] ?? out.month ?? "";
  out.day = String(Number(out.day));
  return out;
}

/** An instant in IST: "2 Dec 2026, 16:31 IST". */
export function formatInstant(iso: string): string {
  const p = istParts(iso);
  return `${p.day} ${p.month} ${p.year}, ${p.hour}:${p.minute} IST`;
}

/** A near-future or recent instant in IST with its weekday: "Mon 7 Dec, 09:00 IST". */
export function formatSchedule(iso: string): string {
  const p = istParts(iso);
  return `${p.weekday} ${p.day} ${p.month}, ${p.hour}:${p.minute} IST`;
}

const RELATIVE_UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["day", 86_400_000],
  ["hour", 3_600_000],
  ["minute", 60_000],
];

/** "in 2 days", "3 hours ago", "in 5 minutes"; under a minute is "just now". */
export function formatRelative(iso: string, now: Date = new Date()): string {
  const diff = new Date(iso).getTime() - now.getTime();
  const rtf = new Intl.RelativeTimeFormat(LOCALE, { numeric: "auto" });
  for (const [unit, ms] of RELATIVE_UNITS) {
    if (Math.abs(diff) >= ms) return rtf.format(Math.round(diff / ms), unit);
  }
  return "just now";
}

const COUNT = new Intl.NumberFormat("en-US");

/** 9283 -> "9,283" (the grouping the weekly note uses). */
export function formatCount(n: number): string {
  return COUNT.format(n);
}

/**
 * Round half away from zero, on the decimal the API meant: 0.0515 * 100 is 5.1499999... in
 * binary, so it is first cut to 12 significant digits (5.15), then rounded (5.2).
 */
function fixed(value: number, digits: number): string {
  const exact = Number(value.toPrecision(12));
  const scale = 10 ** digits;
  const rounded = (Math.sign(exact) * Math.round(Math.abs(exact) * scale)) / scale;
  return (Object.is(rounded, -0) ? 0 : rounded).toFixed(digits);
}

/** A share from 0 to 1: 0.1604 -> "16.0%". */
export function formatPercent(share: number, digits = 1): string {
  return `${fixed(share * 100, digits)}%`;
}

/** A change in share, in percentage points: 0.0515 -> "+5.2 pts". */
export function formatPoints(change: number, digits = 1): string {
  const pts = fixed(change * 100, digits);
  return `${Number(pts) > 0 ? "+" : ""}${pts} pts`;
}

/** An average star rating: 2.9 -> "2.90". */
export function formatRating(avg: number): string {
  return fixed(avg, 2);
}

/** "2026-W48" -> "W48". */
export function weekLabel(runWeek: string): string {
  return runWeek.slice(5);
}

/** Pipeline stage names, as a reader would say them. */
export function stageLabel(stage: string): string {
  const labels: Record<string, string> = {
    pending: "Starting",
    ingesting: "Collecting reviews",
    cleaning: "Cleaning reviews",
    theming: "Finding themes",
    classifying: "Classifying reviews",
    writing: "Writing the note",
    validating: "Checking the note",
    delivering: "Delivering the report",
  };
  return labels[stage] ?? stage;
}

/** The API's `availability` reasons, as shown in place of a missing value. */
export function availabilityText(reason: string): string {
  const texts: Record<string, string> = {
    no_reviews: "No reviews this week",
    not_applicable_to_filter: "Not applicable to this filter",
    date_range_splits_a_week: "Not available when the dates split a week",
    insufficient_sample: "Not enough data",
    no_previous_week: "No previous week to compare",
    reviews_purged: "Reviews purged after 12 weeks",
  };
  return texts[reason] ?? "Not available";
}

/** A review's instant as its IST calendar day: "14 Oct 2026". */
export function formatDay(iso: string): string {
  const p = istParts(iso);
  return `${p.day} ${p.month} ${p.year}`;
}

/** An average star rating with its star: 4.42 -> "4.42 ★" (2 dp, like formatRating). */
export function formatAvg(avg: number): string {
  return `${formatRating(avg)} ★`;
}

/** A review's star rating: 5 -> "5.0 ★". */
export function formatStars(rating: number): string {
  return `${rating.toFixed(1)} ★`;
}

/** Where a review came from. */
export function sourceLabel(source: string): string {
  const labels: Record<string, string> = {
    play_store: "Google Play review",
    app_store: "App Store review",
    csv: "Imported review",
  };
  return labels[source] ?? "Review";
}

export const SENTIMENT_LABELS: Record<string, string> = {
  positive: "Positive",
  neutral: "Neutral",
  negative: "Negative",
};

/** The API's exclusion reasons (cleaning), as a reader would say them. */
export function exclusionLabel(reason: string): string {
  const labels: Record<string, string> = {
    too_short: "too short",
    emoji_only: "emoji only",
    hinglish: "Hinglish",
    non_latin_script: "non-Latin script",
    not_english: "not English",
    empty: "empty",
    duplicate: "duplicate",
  };
  return labels[reason] ?? reason.replaceAll("_", " ");
}
