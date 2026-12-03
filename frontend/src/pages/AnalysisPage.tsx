import type { ReactNode } from "react";

import type { Schemas } from "../api/client";
import { ApiError } from "../api/errors";
import { useAnalysis } from "../api/queries";
import { Empty } from "../components/Empty";
import { ErrorPanel } from "../components/ErrorPanel";
import { Loading } from "../components/Loading";
import { formatSchedule, weekLabel } from "../lib/format";
import { useSelection } from "../shell/selection";

export function PageHeader({
  title,
  description,
  action,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="flex items-end justify-between gap-gutter-lg">
      <div>
        <h1 className="font-headline text-headline-lg text-on-surface">{title}</h1>
        {description && (
          <p className="font-body text-body-md text-on-surface-variant mt-gutter-xs">
            {description}
          </p>
        )}
      </div>
      {action && <div className="shrink-0 print:hidden">{action}</div>}
    </div>
  );
}

type Analysis = Schemas["AnalysisInfo"];

/**
 * Every page of an analysis goes through this: it resolves which analysis is shown and
 * handles loading, the empty state (nothing finalised yet), errors and unknown analyses.
 */
export function AnalysisPage({
  title,
  description,
  action,
  children,
}: {
  title: string;
  description?: (a: Analysis) => ReactNode;
  action?: (a: Analysis) => ReactNode;
  children: (a: Analysis) => ReactNode;
}) {
  const { week, pinned, status } = useSelection();
  const analysis = useAnalysis(week);

  if (!pinned) {
    if (status.isPending) return <Loading label="Loading the latest analysis…" />;
    if (status.isError) {
      return <ErrorPanel error={status.error} onRetry={() => void status.refetch()} />;
    }
    if (!status.data.latest) {
      const s = status.data.schedule;
      return (
        <>
          <PageHeader title={title} />
          <Empty title="No analysis yet" icon="schedule">
            The first analysis ({weekLabel(s.next_run_week)}) runs automatically on{" "}
            {formatSchedule(s.next_run_at)}. Its results appear here when it finishes.
          </Empty>
        </>
      );
    }
  }
  if (analysis.isPending) return <Loading label="Loading the analysis…" />;
  if (analysis.isError) {
    const notFound = analysis.error instanceof ApiError && analysis.error.status === 404;
    return (
      <>
        <PageHeader title={title} />
        {notFound ? (
          <Empty title={`No ${week ? weekLabel(week) : ""} analysis`} icon="search_off">
            There is no finished analysis for {week}. It may not have run yet. Open the latest
            analysis from the menu, or pick another one.
          </Empty>
        ) : (
          <ErrorPanel error={analysis.error} onRetry={() => void analysis.refetch()} />
        )}
      </>
    );
  }
  return (
    <>
      <PageHeader
        title={title}
        description={description?.(analysis.data)}
        action={action?.(analysis.data)}
      />
      {children(analysis.data)}
    </>
  );
}
