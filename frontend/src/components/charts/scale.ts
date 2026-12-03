/**
 * Chart scaling: maps the API's values to pixels. Presentation only; no figure shown to the
 * reader is computed here.
 */

/** The smallest "round" number (1, 2, 2.5, 5 × 10^k) at or above `value`. */
export function niceMax(value: number): number {
  if (value <= 0) return 1;
  const exp = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 2.5, 5, 10]) {
    if (step * exp >= value) return step * exp;
  }
  return 10 * exp;
}

/** Axis tick label: 1200 -> "1.2k". */
export function tickLabel(value: number): string {
  if (value >= 1000) return `${Number((value / 1000).toFixed(1))}k`;
  return String(Number(value.toFixed(2)));
}

/** A rating axis around the data, in half stars, within 1–5. */
export function ratingDomain(values: number[]): [number, number] {
  if (!values.length) return [1, 5];
  const lo = Math.max(1, Math.floor(Math.min(...values) * 2) / 2 - 0.5);
  const hi = Math.min(5, Math.ceil(Math.max(...values) * 2) / 2 + 0.5);
  return hi - lo < 1 ? [Math.max(1, hi - 1), hi] : [lo, hi];
}

/** Consecutive runs of points with a value: a line breaks where data is missing. */
export function segments<T>(points: T[], has: (p: T) => boolean): T[][] {
  const out: T[][] = [];
  let run: T[] = [];
  for (const p of points) {
    if (has(p)) run.push(p);
    else if (run.length) {
      out.push(run);
      run = [];
    }
  }
  if (run.length) out.push(run);
  return out;
}

/** A width in percent for a bar, from a count and the largest count. */
export function barWidth(value: number, max: number): string {
  return `${max > 0 ? (value / max) * 100 : 0}%`;
}
