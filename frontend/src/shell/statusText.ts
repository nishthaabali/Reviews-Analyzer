import type { Schemas } from "../api/client";
import { formatCount, formatSchedule, stageLabel, weekLabel } from "../lib/format";

export type Tone = "ok" | "active" | "waiting" | "alert";

export interface StatusDescription {
  tone: Tone;
  text: string;
  detail: string;
}

/**
 * What the header says about the scheduled analysis (api.md → GET /status). It only
 * reports: an analysis starts on the backend's schedule, and nothing here can start, stop
 * or change one.
 */
export function describeStatus(status: Schemas["PipelineStatus"]): StatusDescription {
  const { current, schedule } = status;
  const week = weekLabel(current.run_week);
  const next = `Next analysis ${formatSchedule(schedule.next_run_at)}`;
  const nextRun = `The next scheduled analysis (${weekLabel(schedule.next_run_week)}) runs ${formatSchedule(schedule.next_run_at)}.`;
  switch (current.state) {
    case "running": {
      const stage = current.stage ? ` · ${stageLabel(current.stage)}` : "";
      const progress = current.progress
        ? ` ${formatCount(current.progress.labelled)} / ${formatCount(current.progress.total)}`
        : "";
      return {
        tone: "active",
        text: `Analysing ${week}${stage}${progress}`,
        detail: `The ${week} analysis is running. Its results appear here when it finishes.`,
      };
    }
    case "waiting":
      return {
        tone: "waiting",
        text: `${week} paused · resumes ${formatSchedule(current.resumes_at ?? schedule.next_run_at)}`,
        detail: `The ${week} analysis stopped partway, for example at the AI provider's daily limit, and resumes by itself.`,
      };
    case "scheduled":
      return { tone: "ok", text: next, detail: `${nextRun} It starts automatically.` };
    case "completed":
      return { tone: "ok", text: next, detail: `The ${week} analysis is finished. ${nextRun}` };
    case "needs_attention":
      return {
        tone: "alert",
        text: `${week} analysis delayed`,
        detail: `This week's analysis stopped and needs a fix on the backend. ${nextRun}`,
      };
    case "missed":
      return {
        tone: "alert",
        text: `${week} analysis didn't run`,
        detail: `This week's scheduled analysis didn't start. ${nextRun}`,
      };
    case "stalled":
      return {
        tone: "alert",
        text: `${week} analysis didn't finish`,
        detail: `This week's analysis started but didn't finish in time. ${nextRun}`,
      };
  }
}
