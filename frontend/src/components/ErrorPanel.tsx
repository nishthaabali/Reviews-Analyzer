import { ApiError, errorTitle } from "../api/errors";
import { Icon } from "./Icon";

/** A readable error with the server's request ID, so it can be quoted. */
export function ErrorPanel({
  error,
  onRetry,
  title,
}: {
  error: unknown;
  onRetry?: () => void;
  /** Overrides the heading picked from the error's code. */
  title?: string;
}) {
  const api = error instanceof ApiError ? error : null;
  const message =
    api?.message ?? (error instanceof Error ? error.message : "An unexpected error occurred.");
  return (
    <section
      role="alert"
      className="bg-surface-container-low border border-negative-container rounded-lg p-gutter-lg flex gap-gutter-md"
    >
      <Icon name="error" className="text-[20px] text-negative shrink-0" />
      <div className="flex flex-col gap-gutter-xs min-w-0">
        <h2 className="font-title text-title-md text-on-surface">{title ?? errorTitle(error)}</h2>
        <p className="font-body text-body-md text-on-surface-variant">{message}</p>
        {api?.requestId && (
          <p className="font-label text-label-sm text-outline">
            Request ID <span className="font-mono text-mono-sm select-all">{api.requestId}</span>
          </p>
        )}
        {onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="self-start mt-gutter-xs px-gutter-md py-gutter-xs rounded bg-surface-container-high border border-outline-variant font-label text-label-md text-on-surface hover:bg-surface-container-highest transition-colors duration-state-change cursor-pointer"
          >
            Try again
          </button>
        )}
      </div>
    </section>
  );
}
