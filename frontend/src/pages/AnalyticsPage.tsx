/**
 * Review Analytics (implementation-plan.md F4), from the export's Review Analytics screen.
 * Every chart follows the filter bar (all in the URL), and every bar or segment applies its
 * own filter, which also narrows the review explorer below. All figures are the API's.
 */
import { Link } from "react-router";

import type { Schemas } from "../api/client";
import { useAnalytics, useThemes } from "../api/queries";
import { Donut } from "../components/charts/Donut";
import { DistributionRows } from "../components/charts/DistributionRows";
import { VolumeChart } from "../components/charts/VolumeChart";
import { ErrorPanel } from "../components/ErrorPanel";
import { FilterBar } from "../components/FilterBar";
import { Loading } from "../components/Loading";
import { ReviewExplorer } from "../components/ReviewExplorer";
import { Panel, panel } from "../components/ui";
import { Unavailable } from "../components/Unavailable";
import { type Filters, type Sentiment, SENTIMENTS } from "../lib/filters";
import {
  exclusionLabel,
  formatAvg,
  formatCount,
  formatPercent,
  formatRating,
  SENTIMENT_LABELS,
} from "../lib/format";
import { explorerPath } from "../lib/links";
import { useFilters } from "../lib/useFilters";
import { useListParams } from "../lib/useListParams";
import { negShareTone, ratingTone, TEXT, type Tone, TONE_HEX } from "../lib/tone";
import { AnalysisPage } from "./AnalysisPage";

type Analytics = Schemas["Analytics"];

/** Toggle one value of a filter: a second click on the same segment removes it. */
function toggle<T>(values: T[], value: T): T[] {
  return values.length === 1 && values[0] === value ? [] : [value];
}

function StarDistribution({
  a,
  filters,
  href,
}: {
  a: Analytics;
  filters: Filters;
  href: (f: Partial<Filters>) => string;
}) {
  const avail = a.availability ?? {};
  return (
    <section
      aria-labelledby="stars-heading"
      className={`col-span-5 ${panel} p-gutter-lg flex flex-col justify-between gap-gutter-md`}
    >
      <header className="flex items-start justify-between gap-gutter-md">
        <div>
          <h2 id="stars-heading" className="font-headline text-headline-md text-on-surface">
            Star Rating Distribution
          </h2>
          <p className="font-body text-body-sm text-on-surface-variant tabular-nums">
            Processed reviews only (n = {formatCount(a.rated_count)})
          </p>
        </div>
        <div className="text-right flex flex-col items-end">
          <span>
            {a.avg_rating === null ? (
              <Unavailable reason={avail.avg_rating} />
            ) : (
              <span className="font-headline text-headline-lg text-on-surface tabular-nums">
                {formatRating(a.avg_rating)}
              </span>
            )}{" "}
            <span className="font-body text-body-sm text-outline">/ 5.0 avg (processed)</span>
          </span>
          <span className="font-body text-body-sm text-on-surface-variant tabular-nums">
            All collected:{" "}
            {a.collected_avg_rating === null ? (
              <Unavailable reason={avail.collected_avg_rating} />
            ) : (
              formatAvg(a.collected_avg_rating)
            )}
          </span>
        </div>
      </header>
      <DistributionRows
        caption="Star rating distribution of processed reviews"
        rows={[5, 4, 3, 2, 1].map((r) => {
          const n = a.rating_distribution[String(r)] ?? 0;
          const selected = filters.ratings.includes(r);
          return {
            key: String(r),
            label: `${r} ★`,
            value: n,
            figure: formatCount(n),
            tone: ratingTone(r),
            selected,
            href: href({ ratings: toggle(filters.ratings, r) }),
            action: selected ? "Remove this filter" : "Show only these",
          };
        })}
      />
      <p className="font-body text-body-sm text-outline">
        Click a rating to filter the charts and the review table; click it again to clear.
      </p>
    </section>
  );
}

function SentimentPanel({
  a,
  filters,
  href,
}: {
  a: Analytics;
  filters: Filters;
  href: (f: Partial<Filters>) => string;
}) {
  const tones: Record<Sentiment, Tone> = {
    positive: "positive",
    neutral: "neutral",
    negative: "negative",
  };
  return (
    <div className={`${panel} p-gutter-lg flex flex-col justify-between gap-gutter-md`}>
      <div>
        <h2 className="font-headline text-headline-md text-on-surface">Sentiment Distribution</h2>
        <p className="font-body text-body-sm text-on-surface-variant tabular-nums">
          Processed reviews ({formatCount(a.processed)})
        </p>
      </div>
      <div className="flex items-center gap-gutter-lg">
        <Donut
          total={a.processed}
          segments={SENTIMENTS.map((s) => ({
            key: s,
            value: a.sentiment_distribution[s] ?? 0,
            color: TONE_HEX[tones[s]],
          }))}
        />
        <ul className="flex flex-col gap-gutter-sm flex-1" aria-label="Sentiment distribution">
          {SENTIMENTS.map((s) => {
            const n = a.sentiment_distribution[s] ?? 0;
            const selected = filters.sentiments.includes(s);
            return (
              <li key={s}>
                <Link
                  to={href({ sentiments: toggle(filters.sentiments, s) })}
                  aria-current={selected ? "true" : undefined}
                  className={`flex items-center justify-between font-mono text-mono-sm tabular-nums rounded px-gutter-xs hover:bg-surface-container ${selected ? "outline outline-1 outline-primary" : ""}`}
                >
                  <span className={TEXT[tones[s]]}>{SENTIMENT_LABELS[s]}</span>{" "}
                  <span className="text-on-surface">
                    {formatCount(n)}
                    <span className="sr-only">
                      . {selected ? "Remove this filter" : "Show only these"}.
                    </span>
                  </span>
                </Link>
              </li>
            );
          })}
        </ul>
      </div>
      <p className="font-body text-body-sm text-outline">
        The model's label for each review's text.
      </p>
    </div>
  );
}

function Funnel({ a }: { a: Analytics }) {
  const avail = a.availability ?? {};
  const collected = a.collected;
  const bar = (value: number | null, cls: string) =>
    value !== null && collected ? (
      <div className="w-full h-3 bg-surface-container-highest rounded-full overflow-hidden">
        <div className={`${cls} h-full`} style={{ width: `${(value / collected) * 100}%` }} />
      </div>
    ) : null;
  const reasons = Object.entries(a.exclusion_reasons ?? {})
    .filter(([, n]) => n > 0)
    .sort((x, y) => y[1] - x[1]);
  return (
    <div className={`${panel} p-gutter-lg flex flex-col justify-between gap-gutter-md`}>
      <div>
        <h2 className="font-headline text-headline-md text-on-surface">Processed vs Excluded</h2>
        <p className="font-body text-body-sm text-on-surface-variant">
          Collected vs. processed reviews
        </p>
      </div>
      <div className="flex flex-col gap-gutter-md">
        {(
          [
            ["Collected", collected, "bg-secondary", "text-on-surface", "collected"],
            ["Processed", a.processed, "bg-positive", "text-positive", "processed"],
            ["Excluded", a.excluded, "bg-outline", "text-outline", "excluded"],
          ] as const
        ).map(([label, value, cls, labelCls, key]) => (
          <div key={label}>
            <div className="flex justify-between font-mono text-mono-sm mb-gutter-xs tabular-nums">
              <span className={labelCls}>{label}</span>
              <span className="text-on-surface">
                {value === null ? <Unavailable reason={avail[key]} /> : formatCount(value)}
              </span>
            </div>
            {bar(value, cls)}
          </div>
        ))}
      </div>
      <p className="font-body text-body-sm text-outline">
        {a.exclusion_reasons === null ? (
          <>
            Exclusion reasons: <Unavailable reason={avail.exclusion_reasons} /> (given for the whole
            analysis only).
          </>
        ) : reasons.length ? (
          <>
            Excluded: {reasons.map(([r, n]) => `${formatCount(n)} ${exclusionLabel(r)}`).join(", ")}
            .
          </>
        ) : (
          "Nothing was excluded."
        )}
      </p>
    </div>
  );
}

function ThemeDistribution({
  a,
  themes,
  filters,
  href,
}: {
  a: Analytics;
  themes: Schemas["ThemeInfo"][];
  filters: Filters;
  href: (f: Partial<Filters>) => string;
}) {
  const negShare = new Map(themes.map((t) => [t.theme_id, t.neg_share]));
  const b = a.other_breakdown;
  return (
    <Panel
      id="theme-dist-heading"
      title="Theme Distribution"
      subtitle={`Share of the ${formatCount(a.processed)} processed reviews matching the filters`}
      className="col-span-6"
    >
      <DistributionRows
        caption="Theme distribution"
        wideLabels
        rows={a.theme_distribution.map((t) => {
          const selected = filters.themes.includes(t.theme_id);
          return {
            key: t.theme_id,
            label: <span title={t.name}>{t.name}</span>,
            value: t.count,
            figure: (
              <>
                {formatCount(t.count)}
                {t.share !== null && ` · ${formatPercent(t.share)}`}
              </>
            ),
            tone: negShareTone(negShare.get(t.theme_id) ?? null),
            selected,
            href: href({ themes: toggle(filters.themes, t.theme_id) }),
            action: selected ? "Remove this filter" : "Show only these",
          };
        })}
      />
      <p className="font-body text-body-sm text-outline tabular-nums">
        Other: {formatCount(b.OTHER ?? 0)} specific issues no theme covers,{" "}
        {formatCount(b.GENERIC ?? 0)} general praise or complaints. Bar colour: the theme's negative
        share over the whole analysis.
      </p>
    </Panel>
  );
}

function AnalyticsBody({ week, weeks }: { week: string; weeks: Schemas["WeekSpan"][] }) {
  const themes = useThemes(week);
  const { filters } = useFilters();
  const { sort } = useListParams();
  const analytics = useAnalytics(week, filters);
  const href = (patch: Partial<Filters>) =>
    explorerPath(week, { ...filters, ...patch }, { sort: sort === "newest" ? undefined : sort });

  return (
    <div className="flex flex-col gap-gutter-xl">
      {themes.isError ? (
        <ErrorPanel error={themes.error} onRetry={() => void themes.refetch()} />
      ) : themes.data ? (
        <FilterBar weeks={weeks} themes={themes.data} />
      ) : (
        <Loading lines={1} label="Loading filters…" />
      )}
      {analytics.isError ? (
        <ErrorPanel error={analytics.error} onRetry={() => void analytics.refetch()} />
      ) : analytics.data ? (
        <>
          <p
            className="font-body text-body-md text-on-surface-variant tabular-nums"
            aria-live="polite"
          >
            <span className="font-title text-title-md text-on-surface">
              {formatCount(analytics.data.processed)}
            </span>{" "}
            processed reviews match these filters.
          </p>
          <div className="grid grid-cols-12 gap-gutter-xl items-stretch">
            <StarDistribution a={analytics.data} filters={filters} href={href} />
            <section
              aria-label="Sentiment and processing"
              className="col-span-7 grid grid-cols-2 gap-gutter-lg items-stretch"
            >
              <SentimentPanel a={analytics.data} filters={filters} href={href} />
              <Funnel a={analytics.data} />
            </section>
          </div>
          <div className="grid grid-cols-12 gap-gutter-xl items-stretch">
            <ThemeDistribution
              a={analytics.data}
              themes={themes.data ?? []}
              filters={filters}
              href={href}
            />
            <Panel
              id="weekly-volume-heading"
              title="Weekly Volume"
              subtitle="Collected and processed reviews per week, under the filters. Click a week to filter."
              className="col-span-6"
            >
              <VolumeChart
                showRating={false}
                label="Reviews collected and processed per week, under the filters"
                points={analytics.data.weekly_volume.map((w) => ({
                  week_id: w.week_id,
                  collected: w.collected,
                  processed: w.processed,
                  avg_rating: null,
                  availability: analytics.data.availability?.["weekly_volume.collected"]
                    ? { collected: analytics.data.availability["weekly_volume.collected"] }
                    : undefined,
                  href: href({ weeks: toggle(filters.weeks, w.week_id), from: null, to: null }),
                }))}
              />
            </Panel>
          </div>
        </>
      ) : (
        <Loading lines={4} label="Loading the analytics…" />
      )}
      <ReviewExplorer week={week} filters={filters} />
    </div>
  );
}

export function AnalyticsPage() {
  return (
    <AnalysisPage
      title="Review Analytics"
      description={() =>
        "Explore star ratings, sentiment mix, the processing funnel and the underlying reviews."
      }
    >
      {(a) => <AnalyticsBody week={a.run_week} weeks={a.weeks} />}
    </AnalysisPage>
  );
}
