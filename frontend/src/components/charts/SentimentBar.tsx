import { formatCount } from "../../lib/format";
import { BG, TEXT, type Tone } from "../../lib/tone";

const ORDER: { key: "positive" | "neutral" | "negative"; label: string; short: string }[] = [
  { key: "positive", label: "Positive", short: "Pos" },
  { key: "neutral", label: "Neutral", short: "Neu" },
  { key: "negative", label: "Negative", short: "Neg" },
];

/**
 * The export's sentiment split bar, with the API's counts under it. Widths follow the counts;
 * the figures shown are the counts themselves.
 */
export function SentimentBar({
  counts,
  order = "positive-first",
  showLegend = true,
}: {
  counts: Record<string, number>;
  order?: "positive-first" | "negative-first";
  showLegend?: boolean;
}) {
  const parts = order === "negative-first" ? [...ORDER].reverse() : ORDER;
  const total = parts.reduce((sum, p) => sum + (counts[p.key] ?? 0), 0);
  const text = parts.map((p) => `${p.label} ${formatCount(counts[p.key] ?? 0)}`).join(", ");
  return (
    <div className="flex flex-col gap-gutter-sm">
      <div
        role="img"
        aria-label={`Sentiment: ${text}`}
        className="w-full h-2.5 rounded-full overflow-hidden flex bg-surface-container-highest"
      >
        {total > 0 &&
          parts.map((p) => (
            <div
              key={p.key}
              className={`h-full ${BG[p.key as Tone]}`}
              style={{ width: `${((counts[p.key] ?? 0) / total) * 100}%` }}
              title={`${p.label}: ${formatCount(counts[p.key] ?? 0)}`}
            />
          ))}
      </div>
      {showLegend && (
        <div
          className="flex items-center justify-between font-mono text-mono-sm tabular-nums"
          aria-hidden="true"
        >
          {parts.map((p) => (
            <span key={p.key} className={TEXT[p.key as Tone]}>
              {formatCount(counts[p.key] ?? 0)} {p.short}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
