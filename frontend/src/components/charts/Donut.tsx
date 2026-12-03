import { formatCount } from "../../lib/format";
import { HEX } from "../../lib/tone";

const R = 46;
const C = 2 * Math.PI * R;

/** The export's sentiment donut. The centre shows the reviews it covers. */
export function Donut({
  segments,
  total,
}: {
  segments: { key: string; value: number; color: string }[];
  total: number;
}) {
  const sum = segments.reduce((s, x) => s + x.value, 0);
  let offset = 0;
  return (
    <svg viewBox="0 0 120 120" className="w-28 h-28 shrink-0" aria-hidden="true">
      <circle cx={60} cy={60} r={R} fill="none" stroke={HEX.surfaceHighest} strokeWidth={14} />
      {sum > 0 &&
        segments.map((s) => {
          const len = (s.value / sum) * C;
          const el = (
            <circle
              key={s.key}
              cx={60}
              cy={60}
              r={R}
              fill="none"
              stroke={s.color}
              strokeWidth={14}
              strokeDasharray={`${len} ${C}`}
              strokeDashoffset={-offset}
              transform="rotate(-90 60 60)"
            />
          );
          offset += len;
          return el;
        })}
      <text
        x={60}
        y={60}
        fill={HEX.onSurface}
        fontFamily="Mulish"
        fontSize={16}
        fontWeight={700}
        textAnchor="middle"
      >
        {formatCount(total)}
      </text>
      <text
        x={60}
        y={75}
        fill={HEX.outline}
        fontFamily="Instrument Sans"
        fontSize={9}
        textAnchor="middle"
      >
        reviews
      </text>
    </svg>
  );
}
