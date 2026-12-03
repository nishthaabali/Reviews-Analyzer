/**
 * Weekly Trends and week detail (implementation-plan.md F4, §2.5), from the export's Weekly
 * Trends screen. The selected week is in the URL (`/trends/:weekId`), so a week can be shared.
 * Significance and "not enough data" are the API's verdicts, shown as given.
 */
import { Link, useNavigate, useParams } from "react-router";

import type { Schemas } from "../api/client";
import { useWeek, useWeeks } from "../api/queries";
import { Async } from "../components/Async";
import { DistributionRows } from "../components/charts/DistributionRows";
import { RatingLine } from "../components/charts/RatingLine";
import { SentimentBar } from "../components/charts/SentimentBar";
import { Empty } from "../components/Empty";
import { MoreLink, Panel, panel, StatRow } from "../components/ui";
import { Unavailable } from "../components/Unavailable";
import {
  availabilityText,
  formatAvg,
  formatCount,
  formatDate,
  formatDateRange,
  formatPercent,
  formatPoints,
  formatRating,
  weekLabel,
} from "../lib/format";
import { explorerPath } from "../lib/links";
import { ratingTone, TEXT } from "../lib/tone";
import { analysisPath } from "../shell/selection";
import { AnalysisPage } from "./AnalysisPage";

type WeekRow = Schemas["WeekRow"];
type ThemeChange = Schemas["ThemeChange"];

const th = "px-gutter-lg py-gutter-md font-label text-label-md text-on-surface-variant";
const td = "px-gutter-lg py-gutter-md font-mono text-mono-sm tabular-nums whitespace-nowrap";

function Rating({ value, reason }: { value: number | null; reason?: string }) {
  if (value === null) return <Unavailable reason={reason} />;
  return <span className={TEXT[ratingTone(Math.round(value))]}>{formatAvg(value)}</span>;
}

function sentimentText(s: Record<string, number>): string {
  return `${formatCount(s.positive ?? 0)} / ${formatCount(s.neutral ?? 0)} / ${formatCount(s.negative ?? 0)}`;
}

/** The week's significant theme changes, or why there are none (the API's verdicts). */
function significantChanges(row: WeekRow): { text: string; tone: "alert" | "muted" } {
  const significant = row.themes.filter((t) => t.significant === true && t.share_change !== null);
  if (significant.length) {
    return {
      tone: "alert",
      text: significant
        .map((t) => `${t.name} ${formatPoints(t.share_change as number)}`)
        .join("; "),
    };
  }
  if (row.themes.length && row.themes.every((t) => t.reason === "no_previous_week")) {
    return { tone: "muted", text: availabilityText("no_previous_week") };
  }
  if (row.themes.length && row.themes.every((t) => t.significant === null)) {
    return { tone: "muted", text: "Not enough data" };
  }
  const someMissing = row.themes.some((t) => t.reason === "insufficient_sample");
  return {
    tone: "muted",
    text: `No significant change${someMissing ? " (some themes: not enough data)" : ""}`,
  };
}

function Significance({ c }: { c: ThemeChange }) {
  if (c.significant === true) return <span className="text-primary">Significant</span>;
  if (c.significant === false) return <span className="text-outline">Not significant</span>;
  return <Unavailable reason={c.reason} />;
}

function Inspector({ row, week }: { row: WeekRow; week: string }) {
  const avail = row.availability ?? {};
  const changes = significantChanges(row);
  return (
    <aside
      aria-labelledby="inspector-heading"
      className={`col-span-4 ${panel} p-gutter-lg flex flex-col justify-between gap-gutter-md`}
    >
      <div>
        <div className="flex items-center justify-between gap-gutter-sm">
          <span className="px-gutter-sm py-gutter-xs rounded bg-surface-container-high border border-outline-variant font-mono text-mono-sm text-primary">
            {weekLabel(row.week_id)} Selected
          </span>
          <span className="font-mono text-mono-sm tabular-nums">
            <Rating value={row.avg_rating} reason={avail.avg_rating} />
            <span className="text-outline"> processed</span>
          </span>
        </div>
        <h2
          id="inspector-heading"
          className="font-headline text-headline-md text-on-surface mt-gutter-sm"
        >
          {formatDateRange(row.start_date, row.end_date)}
        </h2>
        <p
          className={`font-body text-body-md mt-gutter-xs ${changes.tone === "alert" ? "text-on-surface" : "text-on-surface-variant"}`}
        >
          {changes.tone === "alert" ? `Significant change: ${changes.text}.` : `${changes.text}.`}
        </p>
      </div>
      <div className="bg-surface-container border border-outline-variant rounded p-gutter-md flex flex-col gap-gutter-sm">
        <StatRow label="Collected / Processed">
          {row.collected === null ? (
            <Unavailable reason={avail.collected} />
          ) : (
            formatCount(row.collected)
          )}{" "}
          / {formatCount(row.processed)}
        </StatRow>
        <StatRow label="Excluded">
          {row.excluded === null ? (
            <Unavailable reason={avail.excluded} />
          ) : (
            formatCount(row.excluded)
          )}
        </StatRow>
        <StatRow label="Avg rating, all collected">
          <Rating value={row.collected_avg_rating} reason={avail.collected_avg_rating} />
        </StatRow>
        <StatRow label="Top Theme">
          {row.top_theme ? (
            <>
              {row.top_theme.name}
              {row.top_theme.share !== null && ` (${formatPercent(row.top_theme.share)})`}
            </>
          ) : (
            <Unavailable reason={avail.top_theme ?? "no_reviews"} />
          )}
        </StatRow>
        <StatRow label="Other">
          {formatCount(row.other.count)}
          {row.other.share !== null && ` (${formatPercent(row.other.share)})`}
        </StatRow>
        <StatRow label="Sentiment (Pos/Neu/Neg)">{sentimentText(row.sentiment)}</StatRow>
      </div>
      <div className="flex items-center justify-between gap-gutter-md">
        <MoreLink to={explorerPath(week, { weeks: [row.week_id] })}>
          This week's {formatCount(row.processed)} reviews
        </MoreLink>
        <MoreLink to={`${analysisPath(week, `/trends/${row.week_id}`)}#week-detail`}>
          Week detail
        </MoreLink>
      </div>
    </aside>
  );
}

function WeekDetail({ week, weekId }: { week: string; weekId: string }) {
  const detail = useWeek(week, weekId);
  return (
    <section
      id="week-detail"
      aria-labelledby="week-detail-heading"
      className="flex flex-col gap-gutter-md scroll-mt-gutter-xl"
    >
      <h2 id="week-detail-heading" className="font-headline text-headline-md text-on-surface">
        {weekLabel(weekId)} in detail
      </h2>
      <Async query={detail} label={`Loading ${weekLabel(weekId)}…`} lines={4}>
        {(d) => (
          <div className="grid grid-cols-12 gap-gutter-xl items-start">
            <Panel
              id="week-changes-heading"
              title="Theme changes vs the week before"
              subtitle="Share of the week's processed reviews. A change is significant at 5 points or more, when both weeks have enough reviews."
              className="col-span-7"
            >
              <div className="w-full overflow-x-auto">
                <table className="w-full text-left border-collapse">
                  <thead className="bg-surface-container-high border-b border-outline-variant">
                    <tr>
                      <th scope="col" className={th}>
                        Theme
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Reviews
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Share
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Week before
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Change
                      </th>
                      <th scope="col" className={th}>
                        Verdict
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-outline-variant">
                    {d.week.themes.map((c) => (
                      <tr key={c.theme_id}>
                        <td className="px-gutter-lg py-gutter-sm font-body text-body-md text-on-surface">
                          <Link
                            to={explorerPath(week, { weeks: [weekId], themes: [c.theme_id] })}
                            className="hover:text-primary hover:underline"
                          >
                            {c.name}
                          </Link>
                        </td>
                        <td className={`${td} text-right text-on-surface`}>
                          {formatCount(c.count)}
                        </td>
                        <td className={`${td} text-right text-on-surface`}>
                          {c.share === null ? <Unavailable /> : formatPercent(c.share)}
                        </td>
                        <td className={`${td} text-right text-on-surface-variant`}>
                          {c.previous_share === null ? (
                            <Unavailable reason={c.reason} />
                          ) : (
                            formatPercent(c.previous_share)
                          )}
                        </td>
                        <td className={`${td} text-right text-on-surface`}>
                          {c.share_change === null ? "—" : formatPoints(c.share_change)}
                        </td>
                        <td className={`${td}`}>
                          <Significance c={c} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
            <Panel
              id="week-ratings-heading"
              title="Ratings & Sentiment"
              subtitle={`Processed reviews of ${weekLabel(weekId)} (n = ${formatCount(d.analytics.processed)})`}
              className="col-span-5"
            >
              <SentimentBar counts={d.analytics.sentiment_distribution} />
              <DistributionRows
                caption={`Star rating distribution in ${weekLabel(weekId)}`}
                rows={[5, 4, 3, 2, 1].map((r) => {
                  const n = d.analytics.rating_distribution[String(r)] ?? 0;
                  return {
                    key: String(r),
                    label: `${r} ★`,
                    value: n,
                    figure: formatCount(n),
                    tone: ratingTone(r),
                    href: explorerPath(week, { weeks: [weekId], ratings: [r] }),
                    action: "Open them",
                  };
                })}
              />
            </Panel>
          </div>
        )}
      </Async>
    </section>
  );
}

function TrendsBody({ week, analysis }: { week: string; analysis: Schemas["AnalysisInfo"] }) {
  const { weekId } = useParams();
  const navigate = useNavigate();
  const weeks = useWeeks(week);
  return (
    <Async query={weeks} label="Loading the weekly trends…" lines={6}>
      {(t) => {
        const rows = t.weeks;
        const selectedId = weekId ?? rows[rows.length - 1]?.week_id;
        const selected = rows.find((r) => r.week_id === selectedId);
        if (weekId && !selected) {
          return (
            <Empty title={`No week ${weekId}`} icon="search_off">
              {weekId} isn't one of the weeks of the {weekLabel(week)} analysis.{" "}
              <Link to={analysisPath(week, "/trends")} className="text-primary hover:underline">
                See all weeks
              </Link>
              .
            </Empty>
          );
        }
        if (!selected) {
          return <Empty title="No weeks">This analysis has no weeks.</Empty>;
        }
        const rated = rows.filter((r) => r.avg_rating !== null);
        const low = rated.reduce<WeekRow | null>(
          (m, r) => (!m || (r.avg_rating as number) < (m.avg_rating as number) ? r : m),
          null,
        );
        const high = rated.reduce<WeekRow | null>(
          (m, r) => (!m || (r.avg_rating as number) > (m.avg_rating as number) ? r : m),
          null,
        );
        const k = analysis.key_metrics;
        const newestFirst = [...rows].reverse();
        return (
          <>
            <div className="grid grid-cols-12 gap-gutter-xl items-stretch">
              <section
                aria-labelledby="trajectory-heading"
                className={`col-span-8 ${panel} p-gutter-lg flex flex-col justify-between gap-gutter-md`}
              >
                <header className="flex items-center justify-between gap-gutter-md">
                  <div>
                    <h2
                      id="trajectory-heading"
                      className="font-headline text-headline-md text-on-surface"
                    >
                      Rating Trajectory
                    </h2>
                    <p className="font-body text-body-sm text-on-surface-variant">
                      Average star rating per week: processed reviews (solid) and all collected
                      ratings (dashed). Click a week to inspect it.
                    </p>
                  </div>
                  {low && high && low !== high && (
                    <span className="font-mono text-mono-sm tabular-nums text-right shrink-0">
                      <span className="text-negative">
                        Lowest {weekLabel(low.week_id)} ({formatRating(low.avg_rating as number)}★)
                      </span>
                      <span className="text-outline"> · </span>
                      <span className="text-positive">
                        Highest {weekLabel(high.week_id)} ({formatRating(high.avg_rating as number)}
                        ★)
                      </span>
                    </span>
                  )}
                </header>
                <RatingLine
                  label={`Average rating per week of the ${weekLabel(week)} analysis`}
                  selected={selected.week_id}
                  points={rows.map((r) => ({
                    week_id: r.week_id,
                    avg_rating: r.avg_rating,
                    collected_avg_rating: r.collected_avg_rating,
                    availability: r.availability,
                    href: analysisPath(week, `/trends/${r.week_id}`),
                  }))}
                />
              </section>
              <Inspector row={selected} week={week} />
            </div>

            <section aria-labelledby="breakdown-heading" className={`${panel} overflow-hidden`}>
              <header className="p-gutter-lg border-b border-outline-variant flex items-center justify-between">
                <h2
                  id="breakdown-heading"
                  className="font-headline text-headline-md text-on-surface"
                >
                  {rows.length}-Week Breakdown ({weekLabel(rows[rows.length - 1]?.week_id ?? "")} →{" "}
                  {weekLabel(rows[0]?.week_id ?? "")})
                </h2>
                <span className="font-mono text-mono-sm text-outline tabular-nums">
                  Total:{" "}
                  {k.collected === null
                    ? "collected not available"
                    : `${formatCount(k.collected)} collected`}{" "}
                  · {formatCount(k.processed)} processed
                </span>
              </header>
              <div className="w-full overflow-x-auto">
                <table className="w-full text-left border-collapse">
                  <thead className="bg-surface-container-high border-b border-outline-variant">
                    <tr>
                      <th scope="col" className={th}>
                        Week &amp; Date Range
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Collected
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Processed
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Excluded
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        Avg Rating
                      </th>
                      <th scope="col" className={`${th} text-right`}>
                        All Ratings
                      </th>
                      <th scope="col" className={th}>
                        Sentiment (Pos/Neu/Neg)
                      </th>
                      <th scope="col" className={th}>
                        Top Theme · Other
                      </th>
                      <th scope="col" className={th}>
                        Significant Changes
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-outline-variant">
                    {newestFirst.map((r) => {
                      const isSelected = r.week_id === selected.week_id;
                      const avail = r.availability ?? {};
                      const changes = significantChanges(r);
                      const to = analysisPath(week, `/trends/${r.week_id}`);
                      return (
                        <tr
                          key={r.week_id}
                          onClick={() => navigate(to)}
                          className={`cursor-pointer transition-colors duration-state-change ${isSelected ? "bg-surface-container" : "hover:bg-surface-container"}`}
                        >
                          <td className={`${td} whitespace-nowrap`}>
                            <Link
                              to={to}
                              aria-current={isSelected ? "true" : undefined}
                              className={
                                isSelected ? "text-primary" : "text-on-surface hover:text-primary"
                              }
                            >
                              {weekLabel(r.week_id)} · {formatDate(r.start_date, { year: false })} –{" "}
                              {formatDate(r.end_date, { year: false })}
                            </Link>
                          </td>
                          <td className={`${td} text-right text-on-surface-variant`}>
                            {r.collected === null ? (
                              <Unavailable reason={avail.collected} />
                            ) : (
                              formatCount(r.collected)
                            )}
                          </td>
                          <td className={`${td} text-right text-on-surface`}>
                            {formatCount(r.processed)}
                          </td>
                          <td className={`${td} text-right text-on-surface-variant`}>
                            {r.excluded === null ? (
                              <Unavailable reason={avail.excluded} />
                            ) : (
                              formatCount(r.excluded)
                            )}
                          </td>
                          <td className={`${td} text-right`}>
                            <Rating value={r.avg_rating} reason={avail.avg_rating} />
                          </td>
                          <td className={`${td} text-right`}>
                            <Rating
                              value={r.collected_avg_rating}
                              reason={avail.collected_avg_rating}
                            />
                          </td>
                          <td className={`${td} text-on-surface-variant`}>
                            {sentimentText(r.sentiment)}
                          </td>
                          <td className="px-gutter-lg py-gutter-md font-body text-body-md text-on-surface">
                            {r.top_theme ? (
                              r.top_theme.name
                            ) : (
                              <Unavailable reason={avail.top_theme ?? "no_reviews"} />
                            )}
                            <span className="block font-mono text-mono-sm text-outline tabular-nums">
                              Other{" "}
                              {r.other.share === null
                                ? formatCount(r.other.count)
                                : formatPercent(r.other.share)}
                            </span>
                          </td>
                          <td
                            className={`px-gutter-lg py-gutter-md font-body text-body-sm ${changes.tone === "alert" ? "text-on-surface" : "text-on-surface-variant"}`}
                          >
                            {changes.text}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>

            <WeekDetail week={week} weekId={selected.week_id} />
          </>
        );
      }}
    </Async>
  );
}

export function TrendsPage() {
  return (
    <AnalysisPage
      title="Weekly Trends"
      description={(a) =>
        `Week by week across the analysis's ${a.window.weeks} Monday–Sunday weeks (IST), to spot emerging regressions and recoveries.`
      }
    >
      {(a) => <TrendsBody week={a.run_week} analysis={a} />}
    </AnalysisPage>
  );
}
