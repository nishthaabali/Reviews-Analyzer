import { useCallback } from "react";
import { useSearchParams } from "react-router";

import { type Sort, SORTS } from "./links";

/** The review list's sort, page and highlighted review, kept in the URL. */
export function useListParams() {
  const [params, setParams] = useSearchParams();
  const rawSort = params.get("sort");
  const sort: Sort = (SORTS as readonly string[]).includes(rawSort ?? "")
    ? (rawSort as Sort)
    : "newest";
  const rawPage = Number(params.get("page"));
  const page = Number.isInteger(rawPage) && rawPage >= 1 ? rawPage : 1;
  const highlight = params.get("review");

  const setSort = useCallback(
    (next: Sort) =>
      setParams((prev) => {
        const p = new URLSearchParams(prev);
        if (next === "newest") p.delete("sort");
        else p.set("sort", next);
        p.delete("page");
        return p;
      }),
    [setParams],
  );
  const setPage = useCallback(
    (next: number) =>
      setParams((prev) => {
        const p = new URLSearchParams(prev);
        if (next <= 1) p.delete("page");
        else p.set("page", String(next));
        return p;
      }),
    [setParams],
  );
  return { sort, page, highlight, setSort, setPage };
}
