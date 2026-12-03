import { Link } from "react-router";

import { formatCount, formatRating, weekLabel } from "../../lib/format";
import { HEX } from "../../lib/tone";
import { Unavailable } from "../Unavailable";
import { ChartFigure } from "./ChartFigure";
import { niceMax, segments, tickLabel } from "./scale";

export interface VolumePoint {
  week_id: string;
  collected: number | null;
  processed: number;
  avg_rating: number | null;
  /** Why `avg_rating` / `collected` are null, from the API's availability map. */
  availability?: Record<string, string>;
  /** Where clicking the week goes: its reviews. */
  href: string;
}

const W = 680;
const H = 260;
const LEFT = 40;
const RIGHT = 640;
const TOP = 30;
const BASE = 220;
const font = { fontFamily: "Spline Sans Mono", fontSize: 10 };

/**
 * The export's weekly combo chart: collected and processed bars per week, and the processed
 * average rating as a line (right axis). Each week is a link to its reviews.
 */
export function VolumeChart({
  points,
  label,
  showRating = true,
}: {
  points: VolumePoint[];
  label: string;
  /** Draw the average rating line (Overview); Review Analytics shows volumes only. */
  showRating?: boolean;
}) {
  const max = niceMax(Math.max(1, ...points.map((p) => Math.max(p.collected ?? 0, p.processed))));
  const y = (v: number) => BASE - (v / max) * (BASE - TOP);
  const yr = (r: number) => BASE - ((r - 1) / 4) * (BASE - TOP); // 1–5 stars
  const step = (RIGHT - LEFT) / Math.max(1, points.length);
  const cx = (i: number) => LEFT + step * (i + 0.5);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * max);
  const lines = showRating
    ? segments(
        points.map((p, i) => ({ p, i })),
        ({ p }) => p.avg_rating !== null,
      )
    : [];

  return (
    <ChartFigure
      table={{
        caption: label,
        columns: ["Week", "Collected", "Processed", "Avg rating (processed)"].slice(
          0,
          showRating ? 4 : 3,
        ),
        rows: points.map((p) => ({
          key: p.week_id,
          cells: [
            weekLabel(p.week_id),
            p.collected === null ? (
              <Unavailable reason={p.availability?.collected} />
            ) : (
              formatCount(p.collected)
            ),
            formatCount(p.processed),
            p.avg_rating === null ? (
              <Unavailable reason={p.availability?.avg_rating} />
            ) : (
              formatRating(p.avg_rating)
            ),
          ].slice(0, showRating ? 4 : 3),
        })),
      }}
    >
      <div className="relative w-full bg-surface-container border border-outline-variant rounded p-gutter-md">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="group" aria-label={label}>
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
          {(showRating ? [5, 4, 3, 2, 1] : []).map((r) => (
            <text key={r} x={RIGHT + 8} y={yr(r) + 4} fill={HEX.neutral} {...font}>
              {r.toFixed(1)}★
            </text>
          ))}
          {points.map((p, i) => {
            const c = cx(i);
            const summary = `${weekLabel(p.week_id)}: ${p.collected === null ? "collected not available" : `${formatCount(p.collected)} collected`}, ${formatCount(p.processed)} processed${!showRating || p.avg_rating === null ? "" : `, average ${formatRating(p.avg_rating)} stars`}. Open its reviews.`;
            return (
              <Link key={p.week_id} to={p.href} aria-label={summary} className="group">
                <title>{summary}</title>
                <rect
                  x={c - step / 2 + 2}
                  y={TOP}
                  width={step - 4}
                  height={BASE - TOP}
                  fill="transparent"
                  className="group-hover:fill-[#272a31] group-focus:fill-[#272a31]"
                />
                {p.collected !== null && (
                  <rect
                    x={c - 15}
                    y={y(p.collected)}
                    width={14}
                    height={BASE - y(p.collected)}
                    rx={2}
                    fill={HEX.surfaceHighest}
                    stroke={HEX.outline}
                    strokeWidth={0.5}
                  />
                )}
                <rect
                  x={c + 1}
                  y={y(p.processed)}
                  width={14}
                  height={BASE - y(p.processed)}
                  rx={2}
                  fill={HEX.primaryContainer}
                />
                <text x={c} y={238} fill={HEX.outline} textAnchor="middle" {...font}>
                  {weekLabel(p.week_id)}
                </text>
              </Link>
            );
          })}
          {lines.map((run) => (
            <polyline
              key={run[0]?.i}
              fill="none"
              stroke={HEX.neutral}
              strokeWidth={2}
              points={run.map(({ p, i }) => `${cx(i)},${yr(p.avg_rating as number)}`).join(" ")}
              pointerEvents="none"
            />
          ))}
          {points.map((p, i) =>
            !showRating || p.avg_rating === null ? null : (
              <circle
                key={p.week_id}
                cx={cx(i)}
                cy={yr(p.avg_rating)}
                r={3}
                fill={HEX.neutral}
                pointerEvents="none"
              />
            ),
          )}
        </svg>
      </div>
    </ChartFigure>
  );
}
