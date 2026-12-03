import { Link } from "react-router";

import { formatRating, weekLabel } from "../../lib/format";
import { HEX } from "../../lib/tone";
import { Unavailable } from "../Unavailable";
import { ChartFigure } from "./ChartFigure";
import { ratingDomain, segments } from "./scale";

export interface RatingPoint {
  week_id: string;
  avg_rating: number | null;
  collected_avg_rating: number | null;
  availability?: Record<string, string>;
  href: string;
}

const LEFT = 40;
const RIGHT = 630;
const TOP = 30;
const BASE = 170;
const font = { fontFamily: "Spline Sans Mono", fontSize: 10 };

/**
 * The export's rating trajectory: the processed average week by week (solid), with the
 * all-collected average (dashed) for contrast (D6). The lowest and highest processed weeks are
 * marked, as in the export, and the selected week is ringed. Each week links to its detail.
 */
export function RatingLine({
  points,
  selected,
  label,
}: {
  points: RatingPoint[];
  selected?: string;
  label: string;
}) {
  const values = points.flatMap((p) =>
    [p.avg_rating, p.collected_avg_rating].filter((v): v is number => v !== null),
  );
  const [lo, hi] = ratingDomain(values);
  const y = (r: number) => BASE - ((r - lo) / (hi - lo)) * (BASE - TOP);
  const step = (RIGHT - LEFT) / Math.max(1, points.length);
  const cx = (i: number) => LEFT + step * (i + 0.5);
  const ticks: number[] = [];
  for (let t = lo; t <= hi + 1e-9; t += 0.5) ticks.push(t);
  const indexed = points.map((p, i) => ({ p, i }));
  const rated = indexed.filter(({ p }) => p.avg_rating !== null);
  const lowest = rated.reduce<(typeof rated)[number] | null>(
    (m, x) => (!m || (x.p.avg_rating as number) < (m.p.avg_rating as number) ? x : m),
    null,
  );
  const highest = rated.reduce<(typeof rated)[number] | null>(
    (m, x) => (!m || (x.p.avg_rating as number) > (m.p.avg_rating as number) ? x : m),
    null,
  );
  const line = (key: "avg_rating" | "collected_avg_rating") =>
    segments(indexed, ({ p }) => p[key] !== null).map((run) =>
      run.map(({ p, i }) => `${cx(i)},${y(p[key] as number)}`).join(" "),
    );

  return (
    <ChartFigure
      table={{
        caption: label,
        columns: ["Week", "Avg rating (processed)", "Avg rating (all collected)"],
        rows: points.map((p) => ({
          key: p.week_id,
          cells: [
            weekLabel(p.week_id),
            p.avg_rating === null ? (
              <Unavailable reason={p.availability?.avg_rating} />
            ) : (
              formatRating(p.avg_rating)
            ),
            p.collected_avg_rating === null ? (
              <Unavailable reason={p.availability?.collected_avg_rating} />
            ) : (
              formatRating(p.collected_avg_rating)
            ),
          ],
        })),
      }}
    >
      <div className="bg-surface-container border border-outline-variant rounded p-gutter-md">
        <svg viewBox="0 0 660 200" className="w-full h-auto" role="group" aria-label={label}>
          {ticks.map((t, i) => (
            <g key={t}>
              <line
                x1={LEFT}
                x2={RIGHT}
                y1={y(t)}
                y2={y(t)}
                stroke={HEX.outlineVariant}
                strokeDasharray={i === 0 ? undefined : "3 3"}
              />
              <text x={LEFT - 8} y={y(t) + 4} fill={HEX.outline} textAnchor="end" {...font}>
                {t.toFixed(1)}★
              </text>
            </g>
          ))}
          {line("collected_avg_rating").map((pts) => (
            <polyline
              key={pts}
              fill="none"
              stroke={HEX.outline}
              strokeWidth={1.5}
              strokeDasharray="4 4"
              points={pts}
            />
          ))}
          {line("avg_rating").map((pts) => (
            <polyline key={pts} fill="none" stroke={HEX.primary} strokeWidth={2.5} points={pts} />
          ))}
          {indexed.map(({ p, i }) => {
            const isLow = lowest?.i === i && rated.length > 1;
            const isHigh = highest?.i === i && rated.length > 1;
            const color = isLow ? HEX.negative : isHigh ? HEX.positive : HEX.outline;
            const summary = `${weekLabel(p.week_id)}: ${p.avg_rating === null ? "no processed average" : `processed average ${formatRating(p.avg_rating)} stars`}${p.collected_avg_rating === null ? "" : `, all collected ${formatRating(p.collected_avg_rating)} stars`}. Open the week.`;
            return (
              <Link
                key={p.week_id}
                to={p.href}
                aria-label={summary}
                aria-current={p.week_id === selected ? "true" : undefined}
                className="group"
              >
                <title>{summary}</title>
                <rect
                  x={cx(i) - step / 2 + 2}
                  y={TOP - 10}
                  width={step - 4}
                  height={BASE - TOP + 30}
                  fill="transparent"
                  className="group-hover:fill-[#272a31] group-focus:fill-[#272a31]"
                />
                {p.avg_rating !== null && (
                  <circle
                    cx={cx(i)}
                    cy={y(p.avg_rating)}
                    r={isLow || isHigh || p.week_id === selected ? 5 : 3}
                    fill={isLow || isHigh ? color : HEX.primary}
                    stroke={p.week_id === selected ? HEX.onSurface : HEX.surfaceContainer}
                    strokeWidth={2}
                  />
                )}
                <text
                  x={cx(i)}
                  y={188}
                  fill={p.week_id === selected ? HEX.primary : color}
                  textAnchor="middle"
                  {...font}
                >
                  {weekLabel(p.week_id)}
                </text>
              </Link>
            );
          })}
        </svg>
      </div>
    </ChartFigure>
  );
}
