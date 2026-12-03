/**
 * The review explorer (implementation-plan.md F3): the processed reviews under any filters,
 * sorted and paginated, with full text, rating, date, theme and sentiment. Every chart
 * drill-down lands here. Sort, page and a highlighted review live in the URL with the filters.
 */
import { type ReactNode, useEffect, useRef } from "react";
import { useLocation } from "react-router";

import { ApiError } from "../api/errors";
import { REVIEW_PAGE_SIZE, useReviews } from "../api/queries";
import type { Filters } from "../lib/filters";
import {
  formatCount,
  formatDay,
  formatStars,
  SENTIMENT_LABELS,
  sourceLabel,
  weekLabel,
} from "../lib/format";
import { EXPLORER_ID, type Sort, SORT_LABELS, SORTS } from "../lib/links";
import { useListParams } from "../lib/useListParams";
import { ratingTone, sentimentTone, TEXT } from "../lib/tone";
import { Empty } from "./Empty";
import { ErrorPanel } from "./ErrorPanel";
import { Icon } from "./Icon";
import { Loading } from "./Loading";
import { Pagination } from "./Pagination";
import { ReviewText } from "./ReviewText";
import { Chip, panel } from "./ui";

const th = "px-gutter-lg py-gutter-md font-label text-label-md text-on-surface-variant";
const td = "px-gutter-lg py-gutter-md align-top";

export function ReviewExplorer({
  week,
  filters,
  title = "Filtered Processed Reviews",
  actions,
}: {
  week: string;
  filters: Filters;
  title?: string;
  actions?: ReactNode;
}) {
  const { sort, page, highlight, setSort, setPage } = useListParams();
  const reviews = useReviews(week, filters, sort, page);
  const { hash } = useLocation();
  const sectionRef = useRef<HTMLElement>(null);
  const highlightRef = useRef<HTMLTableRowElement>(null);
  const meta = reviews.data?.meta;
  const rows = reviews.data?.data;

  // a drill-down (#reviews) lands on the list; a highlighted review is scrolled to
  useEffect(() => {
    if (hash === `#${EXPLORER_ID}`) sectionRef.current?.scrollIntoView?.({ block: "start" });
  }, [hash]);
  const highlightShown = Boolean(highlight && rows?.some((r) => r.review_id === highlight));
  useEffect(() => {
    if (highlightShown) highlightRef.current?.scrollIntoView?.({ block: "center" });
  }, [highlightShown]);

  const purged = reviews.error instanceof ApiError && reviews.error.code === "reviews_purged";

  return (
    <section
      ref={sectionRef}
      id={EXPLORER_ID}
      aria-labelledby={`${EXPLORER_ID}-heading`}
      className={`${panel} overflow-hidden scroll-mt-gutter-xl`}
    >
      <header className="p-gutter-lg border-b border-outline-variant flex flex-wrap items-center justify-between gap-gutter-md">
        <div>
          <h2
            id={`${EXPLORER_ID}-heading`}
            className="font-headline text-headline-md text-on-surface"
          >
            {title}
          </h2>
          <p
            className="font-body text-body-sm text-on-surface-variant tabular-nums"
            aria-live="polite"
          >
            {meta
              ? `${formatCount(meta.total)} processed review${meta.total === 1 ? "" : "s"} match the current filters`
              : "Loading the matching reviews…"}
          </p>
        </div>
        <div className="flex items-center gap-gutter-md">
          <label className="flex items-center gap-gutter-sm">
            <Icon name="sort" className="text-[16px] text-outline" />
            <span className="sr-only">Sort reviews</span>
            <select
              className="bg-surface-container-low border border-outline-variant rounded px-gutter-md py-gutter-sm font-body text-body-md text-on-surface focus:border-primary"
              value={sort}
              onChange={(e) => setSort(e.target.value as Sort)}
            >
              {SORTS.map((s) => (
                <option key={s} value={s}>
                  {SORT_LABELS[s]}
                </option>
              ))}
            </select>
          </label>
          {actions}
        </div>
      </header>

      {purged ? (
        <div className="p-gutter-lg">
          <Empty title="Reviews purged after 12 weeks" icon="history">
            This analysis is older than the review retention period, so its individual reviews have
            been deleted. Its figures, themes and actions are kept and still shown.
          </Empty>
        </div>
      ) : reviews.isError ? (
        <div className="p-gutter-lg">
          <ErrorPanel error={reviews.error} onRetry={() => void reviews.refetch()} />
        </div>
      ) : !rows || !meta ? (
        <div className="p-gutter-lg">
          <Loading label="Loading reviews…" />
        </div>
      ) : rows.length === 0 ? (
        <div className="p-gutter-lg">
          <Empty title="No reviews match these filters" icon="search_off">
            Change or reset the filters to see more reviews.
          </Empty>
        </div>
      ) : (
        <>
          <div className="w-full overflow-x-auto">
            <table className="w-full text-left border-collapse" aria-busy={reviews.isFetching}>
              <thead className="bg-surface-container-high border-b border-outline-variant">
                <tr>
                  <th scope="col" className={th}>
                    Date &amp; Week
                  </th>
                  <th scope="col" className={th}>
                    Rating
                  </th>
                  <th scope="col" className={th}>
                    Theme &amp; Sentiment
                  </th>
                  <th scope="col" className={th}>
                    Verbatim Customer Review
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-outline-variant">
                {rows.map((r) => {
                  const isHighlight = r.review_id === highlight;
                  return (
                    <tr
                      key={r.review_id}
                      ref={isHighlight ? highlightRef : undefined}
                      aria-current={isHighlight ? "true" : undefined}
                      className={
                        isHighlight
                          ? "bg-secondary-container/40 outline outline-1 outline-primary"
                          : "hover:bg-surface-container transition-colors duration-state-change"
                      }
                    >
                      <td
                        className={`${td} whitespace-nowrap font-mono text-mono-sm text-on-surface-variant tabular-nums`}
                      >
                        <time dateTime={r.date}>{formatDay(r.date)}</time> · {weekLabel(r.week_id)}
                      </td>
                      <td
                        className={`${td} whitespace-nowrap font-mono text-mono-sm tabular-nums ${TEXT[ratingTone(r.rating)]}`}
                      >
                        {formatStars(r.rating)}
                      </td>
                      <td className={`${td} whitespace-nowrap`}>
                        <div className="flex flex-col items-start gap-gutter-xs">
                          <Chip tone={sentimentTone(r.sentiment)}>
                            {r.theme_name ?? "Unthemed"}
                          </Chip>
                          <span
                            className={`font-label text-label-sm ${TEXT[sentimentTone(r.sentiment)]}`}
                          >
                            {r.sentiment ? SENTIMENT_LABELS[r.sentiment] : "No sentiment"}
                          </span>
                        </div>
                      </td>
                      <td className={`${td} min-w-[320px]`}>
                        {r.title && (
                          <p className="font-title text-title-md text-on-surface mb-gutter-xs">
                            {r.title}
                          </p>
                        )}
                        <ReviewText text={r.text} />
                        <p className="mt-gutter-xs font-label text-label-sm text-outline">
                          {sourceLabel(r.source)}
                          {r.app_version && ` · v${r.app_version}`}
                          {r.thumbs_up > 0 && ` · ${formatCount(r.thumbs_up)} found it helpful`}
                          {r.pii_redacted && " · personal details redacted"}
                        </p>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="p-gutter-lg border-t border-outline-variant">
            <Pagination
              page={meta.page}
              pageSize={meta.page_size || REVIEW_PAGE_SIZE}
              total={meta.total}
              onPageChange={setPage}
            />
          </div>
        </>
      )}
    </section>
  );
}
