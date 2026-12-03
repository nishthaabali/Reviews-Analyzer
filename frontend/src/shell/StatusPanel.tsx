/**
 * The fuller analysis status on Overview (implementation-plan.md F5): the latest analysis, the
 * current week's run and the next scheduled one, from `GET /status`. It only reports: there is
 * no button of any kind, because analyses run on the backend's schedule.
 */
import type { Schemas } from "../api/client";
import { Panel, StatRow } from "../components/ui";
import {
  formatCount,
  formatInstant,
  formatRelative,
  formatSchedule,
  stageLabel,
  weekLabel,
} from "../lib/format";
import { describeStatus, type Tone } from "./statusText";

const DOT: Record<Tone, string> = {
  ok: "bg-positive",
  active: "bg-primary motion-safe:animate-pulse",
  waiting: "bg-neutral-sentiment",
  alert: "bg-negative",
};

function capitalise(s: string): string {
  return s ? `${s[0]?.toUpperCase()}${s.slice(1)}` : s;
}

export function StatusPanel({ status }: { status: Schemas["PipelineStatus"] }) {
  const { latest, current, schedule } = status;
  const d = describeStatus(status);
  return (
    <Panel
      id="status-heading"
      title="Analysis status"
      subtitle="Analyses run automatically on a schedule; this panel only reports on them."
    >
      <div role="status" className="flex items-start gap-gutter-sm">
        <span
          aria-hidden="true"
          className={`mt-1.5 w-2 h-2 rounded-full shrink-0 ${DOT[d.tone]}`}
        />
        <div className="flex flex-col gap-gutter-xs">
          <span className="font-title text-title-md text-on-surface tabular-nums">{d.text}</span>
          <span className="font-body text-body-sm text-on-surface-variant">{d.detail}</span>
        </div>
      </div>
      {current.state === "running" && current.progress && current.progress.total > 0 && (
        <div className="flex flex-col gap-gutter-xs">
          <div className="flex justify-between font-mono text-mono-sm tabular-nums">
            <span className="text-on-surface-variant">
              {current.stage ? stageLabel(current.stage) : "Classifying reviews"}
            </span>
            <span className="text-on-surface">
              {formatCount(current.progress.labelled)} / {formatCount(current.progress.total)}
            </span>
          </div>
          <div
            role="progressbar"
            aria-label={`${weekLabel(current.run_week)} analysis progress`}
            aria-valuemin={0}
            aria-valuemax={current.progress.total}
            aria-valuenow={current.progress.labelled}
            className="w-full h-2 bg-surface-container-highest rounded-full overflow-hidden"
          >
            <div
              className="h-full bg-primary rounded-full"
              style={{ width: `${(current.progress.labelled / current.progress.total) * 100}%` }}
            />
          </div>
        </div>
      )}
      <div className="bg-surface-container border border-outline-variant rounded p-gutter-md flex flex-col gap-gutter-sm">
        <StatRow label="Latest analysis">
          {latest
            ? `${weekLabel(latest.run_week)} · ${formatInstant(latest.finalized_at)}`
            : "None yet"}
        </StatRow>
        <StatRow label="Next analysis">
          {weekLabel(schedule.next_run_week)} · {formatSchedule(schedule.next_run_at)} (
          {formatRelative(schedule.next_run_at)})
        </StatRow>
        {current.state === "waiting" && current.resumes_at && (
          <StatRow label={`${weekLabel(current.run_week)} resumes`}>
            {formatSchedule(current.resumes_at)}
          </StatRow>
        )}
        {current.started_at && current.state !== "scheduled" && (
          <StatRow label={`${weekLabel(current.run_week)} started`}>
            {formatInstant(current.started_at)}
          </StatRow>
        )}
      </div>
      <p className="font-body text-body-sm text-outline">
        A new analysis runs every {capitalise(schedule.weekday)} at {schedule.time} IST. A run that
        stops partway is resumed every {schedule.retry_every_hours} hours, for up to{" "}
        {schedule.retry_for_days} days.
      </p>
    </Panel>
  );
}
