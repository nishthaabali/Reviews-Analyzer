import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Schemas } from "../api/client";
import { renderWithProviders } from "../test/render";
import { fixtures } from "../test/server";
import { FilterBar } from "./FilterBar";

const weeks = fixtures.analysis.data.weeks as Schemas["WeekSpan"][];
const themes = fixtures.themes.data as Schemas["ThemeInfo"][];
const location = () => screen.getByTestId("location").textContent;

function renderBar(path = "/analyses/2026-W48/analytics") {
  return renderWithProviders(<FilterBar weeks={weeks} themes={themes} />, path);
}

describe("FilterBar", () => {
  it("offers the analysis's own weeks and themes", () => {
    renderBar();
    const week = screen.getByRole("combobox", { name: "Filter by week" });
    expect(week).toHaveDisplayValue("All 10 weeks");
    expect(screen.getByRole("option", { name: "W47 · 16 Nov – 22 Nov" })).toBeInTheDocument();
    for (const t of themes) {
      expect(screen.getByRole("option", { name: t.name })).toBeInTheDocument();
    }
  });

  it("writes every change to the URL and goes back to page 1", async () => {
    renderBar("/analyses/2026-W48/analytics?page=3&sort=helpful");
    const user = userEvent.setup();
    await user.selectOptions(screen.getByRole("combobox", { name: "Filter by star rating" }), "1");
    expect(location()).toBe("/analyses/2026-W48/analytics?sort=helpful&rating=1");
    await user.selectOptions(screen.getByRole("combobox", { name: "Filter by theme" }), "OTHER");
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Filter by sentiment" }),
      "negative",
    );
    await user.selectOptions(screen.getByRole("combobox", { name: "Filter by week" }), "2026-W45");
    expect(location()).toBe(
      "/analyses/2026-W48/analytics?sort=helpful&week=2026-W45&rating=1&theme=OTHER&sentiment=negative",
    );
  });

  it("reads the filters back from the URL, e.g. a shared link", () => {
    renderBar("/analyses/2026-W48/analytics?rating=1,2&theme=T2");
    expect(screen.getByRole("combobox", { name: "Filter by star rating" })).toHaveDisplayValue(
      "2 selected",
    );
    expect(screen.getByRole("combobox", { name: "Filter by theme" })).toHaveValue("T2");
  });

  it("uses either weeks or a date range, never both", async () => {
    renderBar("/analyses/2026-W48/analytics?week=2026-W45");
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("From date"), "2026-10-01");
    expect(location()).toBe("/analyses/2026-W48/analytics?from=2026-10-01");
    expect(screen.getByRole("combobox", { name: "Filter by week" })).toHaveDisplayValue(
      "All 10 weeks",
    );
  });

  it("resets", async () => {
    renderBar("/analyses/2026-W48/analytics?rating=1&theme=T2&sort=helpful");
    const reset = screen.getByRole("button", { name: "Reset filters" });
    await userEvent.click(reset);
    expect(location()).toBe("/analyses/2026-W48/analytics?sort=helpful");
    expect(reset).toBeDisabled();
  });
});
