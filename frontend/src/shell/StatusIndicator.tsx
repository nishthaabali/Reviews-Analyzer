import type { Schemas } from "../api/client";
import { describeStatus, type StatusDescription, type Tone } from "./statusText";

const DOT: Record<Tone, string> = {
  ok: "bg-positive",
  active: "bg-primary motion-safe:animate-pulse",
  waiting: "bg-neutral-sentiment",
  alert: "bg-negative",
};

export function StatusIndicator({
  status,
  failed,
}: {
  status: Schemas["PipelineStatus"] | undefined;
  failed: boolean;
}) {
  const d: StatusDescription | null = status
    ? describeStatus(status)
    : failed
      ? {
          tone: "alert",
          text: "Status unavailable",
          detail: "The analysis status can't be loaded right now.",
        }
      : null;
  if (!d) return null;
  return (
    <div
      role="status"
      title={d.detail}
      className="inline-flex items-center gap-gutter-sm min-w-0 max-w-[420px]"
    >
      <span aria-hidden="true" className={`w-2 h-2 rounded-full shrink-0 ${DOT[d.tone]}`} />
      <span className="font-label text-label-md text-on-surface truncate whitespace-nowrap tabular-nums">
        {d.text}
      </span>
      <span className="sr-only">. {d.detail}</span>
    </div>
  );
}
