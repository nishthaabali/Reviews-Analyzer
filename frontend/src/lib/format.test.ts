import { describe, expect, it } from "vitest";

import {
  formatAvg,
  formatDay,
  formatStars,
  availabilityText,
  formatCount,
  formatDate,
  formatDateRange,
  formatInstant,
  formatPercent,
  formatPoints,
  formatRating,
  formatRelative,
  formatSchedule,
  stageLabel,
  weekLabel,
} from "./format";

describe("dates are IST", () => {
  it("formats calendar dates as given, never shifted", () => {
    expect(formatDate("2026-09-14")).toBe("14 Sep 2026");
    expect(formatDate("2026-11-22", { year: false })).toBe("22 Nov");
  });

  it("formats ranges, with the year once unless it changes", () => {
    expect(formatDateRange("2026-09-14", "2026-11-22")).toBe("14 Sep – 22 Nov 2026");
    expect(formatDateRange("2026-12-28", "2027-01-03")).toBe("28 Dec 2026 – 3 Jan 2027");
  });

  it("shows UTC instants in IST", () => {
    expect(formatInstant("2026-12-02T11:01:45.893745Z")).toBe("2 Dec 2026, 16:31 IST");
    // 21:30 UTC is already the next day in IST
    expect(formatInstant("2026-12-02T21:30:00Z")).toBe("3 Dec 2026, 03:00 IST");
    expect(formatSchedule("2026-12-07T03:30:00Z")).toBe("Mon 7 Dec, 09:00 IST");
  });

  it("formats relative times", () => {
    const now = new Date("2026-12-03T00:00:00Z");
    expect(formatRelative("2026-12-05T00:00:00Z", now)).toBe("in 2 days");
    expect(formatRelative("2026-12-02T21:00:00Z", now)).toBe("3 hours ago");
    expect(formatRelative("2026-12-03T00:05:00Z", now)).toBe("in 5 minutes");
    expect(formatRelative("2026-12-03T00:00:20Z", now)).toBe("just now");
  });
});

describe("numbers", () => {
  it("formats counts, shares, points and ratings", () => {
    expect(formatCount(9283)).toBe("9,283");
    expect(formatCount(0)).toBe("0");
    expect(formatPercent(0.1604)).toBe("16.0%");
    expect(formatPercent(0.5004, 2)).toBe("50.04%");
    expect(formatPoints(0.0515)).toBe("+5.2 pts");
    expect(formatPoints(-0.0053)).toBe("-0.5 pts");
    expect(formatRating(2.9)).toBe("2.90");
  });
});

describe("labels", () => {
  it("labels weeks, stages and availability reasons", () => {
    expect(weekLabel("2026-W48")).toBe("W48");
    expect(stageLabel("classifying")).toBe("Classifying reviews");
    expect(stageLabel("something_new")).toBe("something_new");
    expect(availabilityText("no_reviews")).toBe("No reviews this week");
    expect(availabilityText("not_applicable_to_filter")).toBe("Not applicable to this filter");
    expect(availabilityText("insufficient_sample")).toBe("Not enough data");
    expect(availabilityText("reviews_purged")).toBe("Reviews purged after 12 weeks");
    expect(availabilityText("brand_new_reason")).toBe("Not available");
  });
});

describe("months", () => {
  it("writes September as Sep, like the other months", () => {
    expect(formatInstant("2026-09-21T12:06:35Z")).toBe("21 Sep 2026, 17:36 IST");
    expect(formatDay("2026-09-21T12:06:35Z")).toBe("21 Sep 2026");
    expect(formatAvg(4.42)).toBe("4.42 ★");
    expect(formatStars(5)).toBe("5.0 ★");
  });
});
