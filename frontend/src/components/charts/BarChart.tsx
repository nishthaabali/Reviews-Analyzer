import { Link } from "react-router";

import { formatCount } from "../../lib/format";
import { HEX } from "../../lib/tone";
import { ChartFigure } from "./ChartFigure";
import { niceMax, tickLabel } from "./scale";

export interface Bar {
  key: string;
  label: string;
  value: number;
  /** Extra text for the table and tooltip, e.g. "12.4% of the week". */
  note?: string;
  href: string;
}

const LEFT = 40;
const RIGHT = 640;
const TOP = 20;
const BASE = 170;
const font = { fontFamily: "Spline Sans Mono", fontSize: 10 };

/** A column per item, in the export's chart style; each column links to its reviews. */
export function BarChart({
  bars,
  label,
  valueLabel,
  itemLabel = "Week",
  color = HEX.primaryContainer,
}: {
  bars: Bar[];
  label: string;
  valueLabel: string;
  itemLabel?: string;
  color?: string;
}) {
  const max = niceMax(Math.max(1, ...bars.map((b) => b.value)));
  const y = (v: number) => BASE - (v / max) * (BASE - TOP);
  const step = (RIGHT - LEFT) / Math.max(1, bars.length);
  const width = Math.min(28, step * 0.6);
  const ticks = [0, 0.5, 1].map((f) => f * max);
  const hasNotes = bars.some((b) => b.note);
  return (
    <ChartFigure
      table={{
        caption: label,
        columns: hasNotes ? [itemLabel, valueLabel, "Detail"] : [itemLabel, valueLabel],
        rows: bars.map((b) => ({
          key: b.key,
          cells: hasNotes
            ? [b.label, formatCount(b.value), b.note ?? ""]
            : [b.label, formatCount(b.value)],
        })),
      }}
    >
      <div className="bg-surface-container border border-outline-variant rounded p-gutter-md">
        <svg viewBox="0 0 660 190" className="w-full h-auto" role="group" aria-label={label}>
          {ticks.map((t) => (
            <g key={t}>
              <line
                x1={LEFT}
                x2={RIGHT}
                y1={y(t)}
                y2={y(t)}
                stroke={HEX.outlineVariant}
                strokeDasharray={t === 0 ? undefined : "3 3"}
              />
              <text x={LEFT - 8} y={y(t) + 4} fill={HEX.outline} textAnchor="end" {...font}>
                {tickLabel(t)}
              </text>
            </g>
          ))}
          {bars.map((b, i) => {
            const c = LEFT + step * (i + 0.5);
            const summary = `${b.label}: ${formatCount(b.value)} ${valueLabel.toLowerCase()}${b.note ? `, ${b.note}` : ""}. Open the reviews.`;
            return (
              <Link key={b.key} to={b.href} aria-label={summary} className="group">
                <title>{summary}</title>
                <rect
                  x={c - step / 2 + 2}
                  y={TOP}
                  width={step - 4}
                  height={BASE - TOP}
                  fill="transparent"
                  className="group-hover:fill-[#272a31] group-focus:fill-[#272a31]"
                />
                <rect
                  x={c - width / 2}
                  y={y(b.value)}
                  width={width}
                  height={BASE - y(b.value)}
                  rx={2}
                  fill={color}
                />
                <text x={c} y={186} fill={HEX.outline} textAnchor="middle" {...font}>
                  {b.label}
                </text>
              </Link>
            );
          })}
        </svg>
      </div>
    </ChartFigure>
  );
}
