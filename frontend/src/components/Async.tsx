import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { ErrorPanel } from "./ErrorPanel";
import { Loading } from "./Loading";

/** One section's data: loading, its error (with the request ID), or the content. */
export function Async<T>({
  query,
  label,
  lines,
  children,
}: {
  query: UseQueryResult<T>;
  label: string;
  lines?: number;
  children: (data: T) => ReactNode;
}) {
  if (query.isError) return <ErrorPanel error={query.error} onRetry={() => void query.refetch()} />;
  if (query.data === undefined) return <Loading label={label} lines={lines} />;
  return <>{children(query.data)}</>;
}
