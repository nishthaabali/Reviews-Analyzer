import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Schemas } from "../api/client";
import { fixtures } from "../test/server";
import { describeStatus } from "./statusText";
import { StatusIndicator } from "./StatusIndicator";

type Status = Schemas["PipelineStatus"];
type Current = Status["current"];

const base = fixtures.status.data as Status; // recorded: W48 finalised, W49 scheduled
const withCurrent = (current: Partial<Current>, schedule: Partial<Status["schedule"]> = {}) =>
  ({
    ...base,
    current: { ...base.current, ...current },
    schedule: { ...base.schedule, ...schedule },
  }) as Status;

const NEXT_WEEK = { next_run_at: "2026-12-07T03:30:00Z", next_run_week: "2026-W50" };

describe("describeStatus: every state of GET /status", () => {
  it("scheduled: the next run", () => {
    expect(describeStatus(base)).toMatchObject({
      tone: "ok",
      text: "Next analysis Thu 3 Dec, 03:00 IST",
    });
  });

  it("running: stage and progress", () => {
    const d = describeStatus(
      withCurrent({
        state: "running",
        stage: "classifying",
        progress: { labelled: 412, total: 1103 },
      }),
    );
    expect(d).toMatchObject({
      tone: "active",
      text: "Analysing W49 · Classifying reviews 412 / 1,103",
    });
    expect(describeStatus(withCurrent({ state: "running", stage: "theming" })).text).toBe(
      "Analysing W49 · Finding themes",
    );
  });

  it("waiting: when it resumes", () => {
    const d = describeStatus(
      withCurrent({ state: "waiting", stage: "classifying", resumes_at: "2026-12-03T06:30:00Z" }),
    );
    expect(d).toMatchObject({ tone: "waiting", text: "W49 paused · resumes Thu 3 Dec, 12:00 IST" });
  });

  it("completed: the next week's run", () => {
    expect(describeStatus(withCurrent({ state: "completed" }, NEXT_WEEK))).toMatchObject({
      tone: "ok",
      text: "Next analysis Mon 7 Dec, 09:00 IST",
    });
  });

  it.each([
    ["needs_attention", "W49 analysis delayed"],
    ["missed", "W49 analysis didn't run"],
    ["stalled", "W49 analysis didn't finish"],
  ] as const)("%s: says so, with the next run", (state, text) => {
    const d = describeStatus(withCurrent({ state }, NEXT_WEEK));
    expect(d).toMatchObject({ tone: "alert", text });
    expect(d.detail).toContain("Mon 7 Dec, 09:00 IST");
  });
});

describe("StatusIndicator", () => {
  it("only reports: it has no button or link", () => {
    render(<StatusIndicator status={base} failed={false} />);
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Next analysis Thu 3 Dec, 03:00 IST");
    expect(status.querySelector("button, a, input, select")).toBeNull();
  });

  it("says when the status can't be loaded", () => {
    render(<StatusIndicator status={undefined} failed />);
    expect(screen.getByRole("status")).toHaveTextContent("Status unavailable");
  });
});
