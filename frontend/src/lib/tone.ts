/**
 * The design's semantic colours (positive / neutral / negative), chosen for a value the API
 * gives. Presentation only: no figure is computed here.
 */
export type Tone = "positive" | "neutral" | "negative" | "muted";

/** 4–5 ★ positive, 3 ★ neutral, 1–2 ★ negative, as in the export. */
export function ratingTone(rating: number): Tone {
  return rating >= 4 ? "positive" : rating >= 3 ? "neutral" : "negative";
}

export function sentimentTone(sentiment: string | null | undefined): Tone {
  return sentiment === "positive" || sentiment === "neutral" || sentiment === "negative"
    ? sentiment
    : "muted";
}

/** A theme's colour from its negative share: mostly negative, mixed, or mostly not. */
export function negShareTone(negShare: number | null): Tone {
  if (negShare === null) return "muted";
  return negShare >= 0.5 ? "negative" : negShare >= 0.25 ? "neutral" : "positive";
}

/**
 * A theme's week-over-week change: coloured only when the API calls it significant, red when
 * a mostly negative theme grows (or a mostly positive one shrinks), green the other way.
 */
export function changeTone(
  shareChange: number | null,
  significant: boolean | null,
  negShare: number | null,
): Tone {
  if (!significant || shareChange === null || shareChange === 0) return "muted";
  const worse = negShare !== null && negShare >= 0.5 ? shareChange > 0 : shareChange < 0;
  return worse ? "negative" : "positive";
}

export const TEXT: Record<Tone, string> = {
  positive: "text-positive",
  neutral: "text-neutral-sentiment",
  negative: "text-negative",
  muted: "text-outline",
};

export const BG: Record<Tone, string> = {
  positive: "bg-positive",
  neutral: "bg-neutral-sentiment",
  negative: "bg-negative",
  muted: "bg-outline",
};

export const CHIP: Record<Tone, string> = {
  positive: "bg-positive-container text-on-positive-container border-positive/30",
  neutral:
    "bg-neutral-sentiment-container text-on-neutral-sentiment-container border-neutral-sentiment/30",
  negative: "bg-negative-container text-on-negative-container border-negative/30",
  muted: "bg-surface-container-high text-on-surface-variant border-outline-variant",
};

/** Hex values for SVG charts (same tokens as index.css). */
export const HEX = {
  primary: "#adc6ff",
  primaryContainer: "#4d8eff",
  positive: "#34d399",
  neutral: "#fbbf24",
  negative: "#fb7185",
  outline: "#8c909f",
  outlineVariant: "#424754",
  surfaceHighest: "#32353c",
  surfaceContainer: "#1d2027",
  onSurface: "#e1e2ec",
} as const;

export const TONE_HEX: Record<Tone, string> = {
  positive: HEX.positive,
  neutral: HEX.neutral,
  negative: HEX.negative,
  muted: HEX.outline,
};
