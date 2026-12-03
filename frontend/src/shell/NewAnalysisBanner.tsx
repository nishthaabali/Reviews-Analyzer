import { Link } from "react-router";

import { Icon } from "../components/Icon";
import { weekLabel } from "../lib/format";
import { analysisPath, useSubPath } from "./selection";

/** On a pinned, older analysis: point to the newer one. (`/` moves on by itself.) */
export function NewAnalysisBanner({
  week,
  latest,
  pinned,
}: {
  week: string;
  latest: string | null;
  pinned: boolean;
}) {
  const sub = useSubPath();
  if (!pinned || !latest || latest <= week) return null;
  const page = sub.split("/")[1];
  return (
    <div
      role="note"
      className="flex items-center justify-between gap-gutter-lg px-gutter-lg py-gutter-sm rounded bg-secondary-container/40 border border-outline-variant print:hidden"
    >
      <p className="flex items-center gap-gutter-sm font-body text-body-md text-on-surface">
        <Icon name="info" className="text-[18px] text-primary" />
        You're viewing the {weekLabel(week)} analysis. A newer one, {weekLabel(latest)}, is
        available.
      </p>
      <Link
        to={analysisPath(latest, page ? `/${page}` : "")}
        className="inline-flex items-center gap-gutter-xs font-label text-label-md text-primary hover:underline"
      >
        View {weekLabel(latest)}
        <Icon name="arrow_forward" className="text-[16px]" />
      </Link>
    </div>
  );
}
