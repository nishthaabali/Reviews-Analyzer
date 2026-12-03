import { formatCount } from "../lib/format";
import { Icon } from "./Icon";

/** "Showing 26–50 of 1,147" with previous / next. Pages are 1-based, as in the API. */
export function Pagination({
  page,
  pageSize,
  total,
  onPageChange,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPageChange: (page: number) => void;
}) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const first = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const last = Math.min(page * pageSize, total);
  const button =
    "inline-flex items-center gap-gutter-xs px-gutter-md py-gutter-xs rounded bg-surface-container-high border border-outline-variant font-label text-label-md text-on-surface hover:bg-surface-container-highest disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors duration-state-change";
  return (
    <nav aria-label="Pagination" className="flex items-center justify-between gap-gutter-lg">
      <p className="font-body text-body-sm text-on-surface-variant tabular-nums">
        {total === 0
          ? "No results"
          : `Showing ${formatCount(first)}–${formatCount(last)} of ${formatCount(total)}`}
      </p>
      <div className="flex items-center gap-gutter-sm">
        <button
          type="button"
          className={button}
          disabled={page <= 1}
          onClick={() => onPageChange(page - 1)}
        >
          <Icon name="chevron_left" className="text-[16px]" />
          Previous
        </button>
        <span className="font-mono text-mono-sm text-outline tabular-nums">
          Page {page} of {totalPages}
        </span>
        <button
          type="button"
          className={button}
          disabled={page >= totalPages}
          onClick={() => onPageChange(page + 1)}
        >
          Next
          <Icon name="chevron_right" className="text-[16px]" />
        </button>
      </div>
    </nav>
  );
}
