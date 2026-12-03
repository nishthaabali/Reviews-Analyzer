import type { ReactNode } from "react";
import { Link } from "react-router";

import { BG, type Tone } from "../../lib/tone";

export interface DistributionRow {
  key: string;
  label: ReactNode;
  /** Bar length: the row's count. */
  value: number;
  /** The figure printed at the end of the row (the API's count, and share if it gives one). */
  figure: ReactNode;
  tone: Tone;
  href: string;
  selected?: boolean;
  /** What following the link does, for screen readers, e.g. "Show only these". */
  action: string;
}

/**
 * The export's horizontal distribution rows (star ratings, themes): label, bar and figure.
 * Each row is a link that applies its segment as a filter, so the drill-down is a URL.
 */
export function DistributionRows({
  rows,
  caption,
  wideLabels = false,
}: {
  rows: DistributionRow[];
  caption: string;
  /** Room for long labels (theme names) instead of short ones (star ratings). */
  wideLabels?: boolean;
}) {
  const [label, bar] = wideLabels ? ["col-span-5", "col-span-4"] : ["col-span-3", "col-span-6"];
  const max = Math.max(1, ...rows.map((r) => r.value));
  return (
    <ul aria-label={caption} className="flex flex-col gap-gutter-sm">
      {rows.map((r) => (
        <li key={r.key}>
          <Link
            to={r.href}
            aria-current={r.selected ? "true" : undefined}
            className={`grid grid-cols-12 items-center gap-gutter-sm rounded p-gutter-xs transition-colors duration-state-change hover:bg-surface-container ${r.selected ? "bg-surface-container outline outline-1 outline-primary" : ""}`}
          >
            <span
              className={`${label} font-mono text-mono-sm text-on-surface tabular-nums truncate`}
            >
              {r.label}
            </span>{" "}
            <span
              aria-hidden="true"
              className={`${bar} h-3 bg-surface-container-highest rounded-full overflow-hidden`}
            >
              <span
                className={`block h-full rounded-full ${BG[r.tone]}`}
                style={{ width: `${(r.value / max) * 100}%` }}
              />
            </span>{" "}
            <span className="col-span-3 text-right font-mono text-mono-sm text-on-surface-variant tabular-nums">
              {r.figure}
              <span className="sr-only">. {r.action}.</span>
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}
