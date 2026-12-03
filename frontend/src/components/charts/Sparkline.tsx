import { formatCount, formatPercent, weekLabel } from "../../lib/format";
import { ChartFigure } from "./ChartFigure";

/** The export's 64-px trend line of a theme's weekly volume, newest point dotted. */
export function Sparkline({
  points,
  color,
  label,
}: {
  points: { week_id: string; count: number; share: number | null }[];
  color: string;
  label: string;
}) {
  const max = Math.max(1, ...points.map((p) => p.count));
  const x = (i: number) => 10 + (240 * i) / Math.max(1, points.length - 1);
  const y = (v: number) => 56 - (v / max) * 46;
  const last = points.length - 1;
  return (
    <ChartFigure
      table={{
        caption: label,
        columns: ["Week", "Reviews", "Share of the week"],
        rows: points.map((p) => ({
          key: p.week_id,
          cells: [
            weekLabel(p.week_id),
            formatCount(p.count),
            p.share === null ? "Not available" : formatPercent(p.share),
          ],
        })),
      }}
    >
      <svg viewBox="0 0 260 64" className="w-full h-16" aria-hidden="true">
        <polyline
          fill="none"
          stroke={color}
          strokeWidth={2}
          points={points.map((p, i) => `${x(i)},${y(p.count)}`).join(" ")}
        />
        {last >= 0 && <circle cx={x(last)} cy={y(points[last]?.count ?? 0)} r={3} fill={color} />}
      </svg>
    </ChartFigure>
  );
}
