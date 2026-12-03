import { describe, expect, it } from "vitest";

import { hasFilters, NO_FILTERS, parseFilters, toApiQuery, withFilters } from "./filters";

const parse = (q: string) => parseFilters(new URLSearchParams(q));

describe("parseFilters", () => {
  it("reads comma lists and repeated parameters", () => {
    expect(parse("week=2026-W46,2026-W45&week=2026-W46&rating=2,1&theme=T1,OTHER")).toEqual({
      weeks: ["2026-W45", "2026-W46"],
      from: null,
      to: null,
      ratings: [1, 2],
      themes: ["T1", "OTHER"],
      sentiments: [],
    });
  });

  it("drops malformed values", () => {
    expect(
      parse("week=W45&rating=9,one,3&theme=GENERIC,T2&sentiment=angry,negative&from=yesterday"),
    ).toEqual({ ...NO_FILTERS, ratings: [3], themes: ["T2"], sentiments: ["negative"] });
    expect(parse("from=2026-02-30").from).toBeNull(); // not a real day
  });

  it("prefers weeks over a date range, which the API refuses together", () => {
    const f = parse("week=2026-W45&from=2026-10-01&to=2026-10-31");
    expect(f.weeks).toEqual(["2026-W45"]);
    expect([f.from, f.to]).toEqual([null, null]);
  });

  it("drops a reversed date range", () => {
    expect(parse("from=2026-10-31&to=2026-10-01")).toEqual(NO_FILTERS);
    expect(parse("from=2026-10-01&to=2026-10-31")).toMatchObject({
      from: "2026-10-01",
      to: "2026-10-31",
    });
  });
});

describe("withFilters", () => {
  it("writes only filter parameters and keeps the rest", () => {
    const base = new URLSearchParams("sort=helpful&rating=5");
    const next = withFilters(base, { ...NO_FILTERS, ratings: [1, 2], themes: ["T2"] });
    expect(next.toString()).toBe("sort=helpful&rating=1%2C2&theme=T2");
  });

  it("round-trips", () => {
    const f = parse("week=2026-W45&rating=1&theme=OTHER&sentiment=negative");
    expect(parseFilters(withFilters(new URLSearchParams(), f))).toEqual(f);
  });

  it("removes everything when reset", () => {
    expect(withFilters(new URLSearchParams("week=2026-W45&page=3"), NO_FILTERS).toString()).toBe(
      "page=3",
    );
  });
});

describe("toApiQuery", () => {
  it("matches the API's query parameters", () => {
    expect(toApiQuery(parse("week=2026-W45,2026-W46&rating=1,2&sentiment=negative"))).toEqual({
      week: ["2026-W45", "2026-W46"],
      rating: "1,2",
      sentiment: "negative",
    });
    expect(toApiQuery(NO_FILTERS)).toEqual({});
    expect(hasFilters(NO_FILTERS)).toBe(false);
    expect(hasFilters(parse("theme=T1"))).toBe(true);
  });
});
