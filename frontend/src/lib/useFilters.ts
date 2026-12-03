import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";

import { type Filters, NO_FILTERS, parseFilters, withFilters } from "./filters";

/**
 * The review filters in the URL. Changing them goes back to page 1 and drops a highlighted
 * review, which belonged to the old selection.
 */
export function useFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => parseFilters(params), [params]);
  const setFilters = useCallback(
    (next: Filters) =>
      setParams((prev) => {
        const p = withFilters(prev, next);
        p.delete("page");
        p.delete("review");
        return p;
      }),
    [setParams],
  );
  /** Change some filters, on top of the URL as it is now (not as of the last render). */
  const updateFilters = useCallback(
    (patch: Partial<Filters>) =>
      setParams((prev) => {
        const p = withFilters(prev, { ...parseFilters(prev), ...patch });
        p.delete("page");
        p.delete("review");
        return p;
      }),
    [setParams],
  );
  const reset = useCallback(() => setFilters(NO_FILTERS), [setFilters]);
  return { filters, setFilters, updateFilters, reset };
}
