import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/errors";
import { Empty } from "./Empty";
import { ErrorPanel } from "./ErrorPanel";
import { Loading } from "./Loading";
import { Pagination } from "./Pagination";
import { Unavailable } from "./Unavailable";

describe("ErrorPanel", () => {
  it("shows a readable message and the request ID", async () => {
    const retry = vi.fn();
    render(
      <ErrorPanel
        error={
          new ApiError({
            status: 503,
            code: "database_unavailable",
            message: "The database can't be opened.",
            requestId: "abc123",
          })
        }
        onRetry={retry}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("The analysis data is temporarily unavailable");
    expect(alert).toHaveTextContent("The database can't be opened.");
    expect(alert).toHaveTextContent("Request ID abc123");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("handles errors that aren't from the API", () => {
    render(<ErrorPanel error={new Error("Boom")} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Something went wrong");
    expect(screen.queryByText(/Request ID/)).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("Unavailable", () => {
  it("renders the reason, never 0", () => {
    render(<Unavailable reason="not_applicable_to_filter" />);
    expect(screen.getByText("Not applicable to this filter")).toBeInTheDocument();
    expect(screen.queryByText("0")).toBeNull();
  });
});

describe("Loading and Empty", () => {
  it("announce themselves", () => {
    render(
      <>
        <Loading label="Loading the analysis…" />
        <Empty title="No analysis yet">It runs on Monday.</Empty>
      </>,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Loading the analysis…");
    expect(screen.getByRole("heading", { name: "No analysis yet" })).toBeInTheDocument();
  });
});

describe("Pagination", () => {
  it("shows the range and moves between pages", async () => {
    const onPageChange = vi.fn();
    render(<Pagination page={2} pageSize={25} total={1147} onPageChange={onPageChange} />);
    expect(screen.getByText("Showing 26–50 of 1,147")).toBeInTheDocument();
    expect(screen.getByText("Page 2 of 46")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Previous/ }));
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    expect(onPageChange.mock.calls).toEqual([[1], [3]]);
  });

  it("disables what can't be done", () => {
    const { rerender } = render(
      <Pagination page={1} pageSize={25} total={0} onPageChange={() => undefined} />,
    );
    expect(screen.getByText("No results")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Previous/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Next/ })).toBeDisabled();
    rerender(<Pagination page={46} pageSize={25} total={1147} onPageChange={() => undefined} />);
    expect(screen.getByText("Showing 1,126–1,147 of 1,147")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Next/ })).toBeDisabled();
  });
});
