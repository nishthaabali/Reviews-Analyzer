import { useNavigate } from "react-router";

import type { Schemas } from "../api/client";
import { useAnalyses } from "../api/queries";
import { Icon } from "../components/Icon";
import { formatDateRange, weekLabel } from "../lib/format";
import { analysisPath, useSubPath } from "./selection";

const chip =
  "inline-flex items-center gap-gutter-sm pl-gutter-md rounded bg-surface-container border border-outline-variant whitespace-nowrap shrink-0";

/**
 * The analysis window, which is also the analysis picker: the export's window chip, with
 * every finalised analysis to choose from (latest by default). Choosing one keeps the page
 * (Themes, Trends, ...) but not its filters or theme and week IDs, which belong to one
 * analysis. Until the list loads it shows the window alone.
 */
export function AnalysisSelector({
  analysis,
  latest,
}: {
  analysis: Schemas["AnalysisInfo"];
  latest: string | null;
}) {
  const navigate = useNavigate();
  const sub = useSubPath();
  const items = useAnalyses().data ?? [];
  const week = analysis.run_week;
  const label = (a: Schemas["AnalysisInfo"]) =>
    `${weekLabel(a.run_week)} · ${formatDateRange(a.window.start, a.window.end)}${a.run_week === latest ? " (latest)" : ""}`;

  if (!items.some((a) => a.run_week === week)) {
    return (
      <div className={`${chip} pr-gutter-md py-gutter-xs`}>
        <Icon name="date_range" className="text-[16px] text-primary" />
        <span className="font-mono text-mono-sm text-on-surface tabular-nums">
          {label(analysis)}
        </span>
      </div>
    );
  }
  return (
    <label className={chip} title={`${analysis.window.weeks}-week analysis window`}>
      <Icon name="date_range" className="text-[16px] text-primary" />
      <span className="sr-only">Analysis</span>
      <select
        className="bg-transparent py-gutter-xs pr-gutter-sm font-mono text-mono-sm text-on-surface tabular-nums cursor-pointer focus:outline-none"
        value={week}
        onChange={(e) => {
          const page = sub.split("/")[1];
          navigate(analysisPath(e.target.value, page ? `/${page}` : ""));
        }}
      >
        {items.map((a) => (
          <option key={a.run_week} value={a.run_week} className="bg-surface-container">
            {label(a)}
          </option>
        ))}
      </select>
    </label>
  );
}
