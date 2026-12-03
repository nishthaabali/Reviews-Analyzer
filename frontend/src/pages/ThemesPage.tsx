/**
 * Themes & Insights and the theme detail page (implementation-plan.md F3), from the export's
 * Themes & Insights screen: the distribution and sentiment mix, then one expandable card per
 * theme. Other is shown as a theme of its own (D10).
 */
import { useState } from "react";
import { Link, useParams } from "react-router";

import type { Schemas } from "../api/client";
import { ApiError } from "../api/errors";
import { useTheme, useThemeDetails, useThemes, useWeeks } from "../api/queries";
import { Async } from "../components/Async";
import { BarChart } from "../components/charts/BarChart";
import { DistributionRows } from "../components/charts/DistributionRows";
import { SentimentBar } from "../components/charts/SentimentBar";
import { Sparkline } from "../components/charts/Sparkline";
import { Empty } from "../components/Empty";
import { ErrorPanel } from "../components/ErrorPanel";
import { Icon } from "../components/Icon";
import { Loading } from "../components/Loading";
import { ReviewCard } from "../components/ReviewCard";
import { ReviewExplorer } from "../components/ReviewExplorer";
import { Chip, inset, MoreLink, Panel, panel, StatRow, Swatch } from "../components/ui";
import { Unavailable } from "../components/Unavailable";
import { NO_FILTERS, type Sentiment } from "../lib/filters";
import {
  formatAvg,
  formatCount,
  formatDateRange,
  formatPercent,
  formatRating,
  SENTIMENT_LABELS,
  weekLabel,
} from "../lib/format";
import { explorerPath } from "../lib/links";
import { BG, negShareTone, ratingTone, type Tone, TONE_HEX } from "../lib/tone";
import { analysisPath } from "../shell/selection";
import { AnalysisPage } from "./AnalysisPage";
import { WowChange } from "./OverviewPage";

type Theme = Schemas["ThemeInfo"];
type Detail = Schemas["ThemeDetail"];

const SENTIMENT_ORDER: Sentiment[] = ["negative", "neutral", "positive"];

/** Rank by count among the named themes; Other has none. */
function rankOf(themes: Theme[], t: Theme): string {
  if (t.is_other) return "—";
  return `#${themes.filter((x) => !x.is_other).indexOf(t) + 1}`;
}

function NegChip({ theme }: { theme: Theme }) {
  if (theme.neg_share === null) return <Unavailable reason={theme.availability?.neg_share} />;
  return (
    <Chip tone={negShareTone(theme.neg_share)}>{formatPercent(theme.neg_share, 0)} Negative</Chip>
  );
}

function ThemeTerms({ theme }: { theme: Theme }) {
  const lists: [string, string[]][] = [
    ["Includes", theme.includes],
    ["Excludes", theme.excludes],
    ["Keywords", theme.keywords],
  ];
  const shown = lists.filter(([, items]) => items.length > 0);
  if (!shown.length) return null;
  return (
    <dl className="flex flex-col gap-gutter-sm">
      {shown.map(([label, items]) => (
        <div key={label} className="flex flex-col gap-gutter-xs">
          <dt className="font-label text-label-md text-on-surface-variant">{label}</dt>
          <dd className="flex flex-wrap gap-gutter-xs">
            {items.map((i) => (
              <span
                key={i}
                className="px-gutter-sm py-px rounded bg-surface-container-high border border-outline-variant font-label text-label-sm text-on-surface-variant"
              >
                {i}
              </span>
            ))}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** The sentiment mix of every theme, each segment a link to its reviews. */
function DistributionChart({
  week,
  themes,
  details,
}: {
  week: string;
  themes: Theme[];
  details: Map<string, Detail>;
}) {
  const max = Math.max(1, ...themes.map((t) => t.count));
  const other = themes.find((t) => t.is_other);
  return (
    <Panel
      id="dist-heading"
      title="Theme Distribution & Sentiment Mix"
      subtitle={
        <>
          Relative prominence of each theme within processed reviews
          {other &&
            ` (Other holds ${formatCount(other.count)}: specific issues no theme covers, plus general praise or complaints)`}
        </>
      }
      action={
        <div className="flex items-center gap-gutter-lg">
          <Swatch className="bg-negative" label="Negative" />
          <Swatch className="bg-neutral-sentiment" label="Neutral" />
          <Swatch className="bg-positive" label="Positive" />
        </div>
      }
    >
      <div className="grid grid-cols-1 gap-gutter-sm">
        {themes.map((t) => {
          const d = details.get(t.theme_id);
          return (
            <div key={t.theme_id} className="grid grid-cols-12 items-center gap-gutter-md">
              <Link
                to={analysisPath(week, `/themes/${t.theme_id}`)}
                className="col-span-3 font-title text-title-md text-on-surface hover:text-primary truncate"
              >
                {t.is_other ? "" : `${rankOf(themes, t).slice(1)}. `}
                {t.name}
              </Link>
              <div
                className="col-span-7 h-6 bg-surface-container rounded overflow-hidden flex border border-outline-variant"
                role="group"
                aria-label={`${t.name}: sentiment of its ${formatCount(t.count)} reviews`}
              >
                {d ? (
                  SENTIMENT_ORDER.map((s) => {
                    const n = d.sentiment[s] ?? 0;
                    if (!n) return null;
                    return (
                      <Link
                        key={s}
                        to={explorerPath(week, { themes: [t.theme_id], sentiments: [s] })}
                        className={`h-full ${BG[s as Tone]} hover:opacity-80 focus:opacity-80`}
                        style={{ width: `${(n / max) * 100}%` }}
                        title={`${SENTIMENT_LABELS[s]}: ${formatCount(n)}`}
                        aria-label={`${t.name}, ${SENTIMENT_LABELS[s]}: ${formatCount(n)} reviews. Open them.`}
                      />
                    );
                  })
                ) : (
                  <div
                    className="h-full bg-outline-variant motion-safe:animate-pulse"
                    style={{ width: `${(t.count / max) * 100}%` }}
                  />
                )}
              </div>
              <span className="col-span-2 text-right font-mono text-mono-sm text-on-surface tabular-nums">
                {formatCount(t.count)}
                {t.share !== null && ` · ${formatPercent(t.share)}`}
              </span>
            </div>
          );
        })}
      </div>
    </Panel>
  );
}

function Examples({ detail, week }: { detail: Detail; week: string }) {
  const neg = detail.negative_examples[0];
  const pos = detail.positive_examples[0];
  if (!neg && !pos) {
    return (
      <p className="font-body text-body-md text-outline">This theme has no example reviews.</p>
    );
  }
  return (
    <div className="grid grid-cols-2 gap-gutter-md items-start">
      {neg && <ReviewCard review={neg} runWeek={week} label="Negative example" showTheme={false} />}
      {pos ? (
        <ReviewCard review={pos} runWeek={week} label="Positive example" showTheme={false} />
      ) : (
        <p className={`${inset} p-gutter-md font-body text-body-md text-outline`}>
          No positive review in this theme.
        </p>
      )}
    </div>
  );
}

function ThemeCard({
  theme: t,
  rank,
  detail,
  change,
  week,
  defaultOpen,
}: {
  theme: Theme;
  rank: string;
  detail: { data?: Detail; error: unknown; isError: boolean };
  change: Schemas["ThemeChange"] | undefined;
  week: string;
  defaultOpen: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = `theme-${t.theme_id}-body`;
  const d = detail.data;
  return (
    <article id={t.theme_id} className={`${panel} overflow-hidden`}>
      <h3>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => setOpen(!open)}
          className="w-full p-gutter-lg flex items-center justify-between gap-gutter-lg text-left hover:bg-surface-container transition-colors duration-state-change cursor-pointer"
        >
          <span className="flex items-center gap-gutter-md min-w-0">
            <span className="inline-flex items-center justify-center min-w-[32px] h-8 px-gutter-sm rounded bg-surface-container-high border border-outline-variant font-mono text-mono-sm text-on-surface tabular-nums">
              {rank}
            </span>
            <span className="min-w-0 flex flex-col">
              <span className="flex items-center gap-gutter-sm">
                <span className="font-headline text-headline-md text-on-surface">{t.name}</span>
                <NegChip theme={t} />
                {t.note_rank !== null && <Chip tone="muted">#{t.note_rank} in the note</Chip>}
              </span>
              {t.summary && (
                <span className="font-body text-body-sm text-on-surface-variant mt-gutter-xs">
                  {t.summary}
                </span>
              )}
            </span>
          </span>
          <span className="flex items-center gap-gutter-xl shrink-0">
            <span className="text-right flex flex-col">
              <span className="font-mono text-mono-sm text-on-surface tabular-nums">
                {formatCount(t.count)} reviews
                {t.share !== null && ` (${formatPercent(t.share)})`}
              </span>
              <WowChange change={change} negShare={t.neg_share} />
            </span>
            <Icon
              name="chevron_right"
              className={`text-[20px] text-on-surface-variant transition-transform duration-state-change ${open ? "-rotate-90" : "rotate-90"}`}
            />
          </span>
        </button>
      </h3>
      <div id={bodyId} hidden={!open} className="p-gutter-lg pt-0 border-t border-outline-variant">
        {detail.isError ? (
          <div className="pt-gutter-lg">
            <ErrorPanel error={detail.error} />
          </div>
        ) : !d ? (
          <div className="pt-gutter-lg">
            <Loading label={`Loading ${t.name}…`} />
          </div>
        ) : (
          <div className="grid grid-cols-12 gap-gutter-lg pt-gutter-lg">
            <div
              className={`col-span-4 ${inset} p-gutter-md flex flex-col justify-between gap-gutter-md`}
            >
              <div>
                <h4 className="font-label text-label-md text-on-surface-variant mb-gutter-sm">
                  Sentiment Breakdown
                </h4>
                <SentimentBar counts={d.sentiment} order="negative-first" />
              </div>
              <div>
                <h4 className="font-label text-label-md text-on-surface-variant mb-gutter-xs">
                  {d.weekly.length}-Week Volume Trend ({weekLabel(d.weekly[0]?.week_id ?? "")} →{" "}
                  {weekLabel(d.weekly[d.weekly.length - 1]?.week_id ?? "")})
                </h4>
                <Sparkline
                  points={d.weekly}
                  color={TONE_HEX[negShareTone(t.neg_share)]}
                  label={`${t.name}: reviews per week`}
                />
              </div>
              <StatRow label="Avg rating (processed)">
                {t.avg_rating === null ? (
                  <Unavailable reason={t.availability?.avg_rating} />
                ) : (
                  formatAvg(t.avg_rating)
                )}
              </StatRow>
            </div>
            <div className="col-span-8 flex flex-col gap-gutter-md">
              <Examples detail={d} week={week} />
              <div className="flex items-center justify-between gap-gutter-md">
                <MoreLink to={analysisPath(week, `/themes/${t.theme_id}`)}>
                  Theme details and all {formatCount(t.count)} reviews
                </MoreLink>
                <MoreLink to={explorerPath(week, { themes: [t.theme_id] })}>
                  Filter in Review Analytics
                </MoreLink>
              </div>
            </div>
          </div>
        )}
      </div>
    </article>
  );
}

function ThemeList({ week }: { week: string }) {
  const themes = useThemes(week);
  const weeks = useWeeks(week);
  const ids = themes.data?.map((t) => t.theme_id) ?? [];
  const details = useThemeDetails(week, ids);
  const detailMap = new Map(
    details.flatMap((q, i) => (q.data && ids[i] ? [[ids[i], q.data] as const] : [])),
  );
  const changes = new Map((weeks.data?.wow?.changes ?? []).map((c) => [c.theme_id, c]));
  return (
    <Async query={themes} label="Loading the themes…" lines={5}>
      {(list) =>
        list.length === 0 ? (
          <Empty title="No themes" icon="category">
            This analysis has no themes.
          </Empty>
        ) : (
          <>
            <DistributionChart week={week} themes={list} details={detailMap} />
            <section aria-labelledby="theme-cards-heading" className="flex flex-col gap-gutter-md">
              <h2 id="theme-cards-heading" className="sr-only">
                Detailed theme breakdowns
              </h2>
              {list.map((t, i) => (
                <ThemeCard
                  key={t.theme_id}
                  theme={t}
                  rank={rankOf(list, t)}
                  detail={details[i] ?? { error: null, isError: false }}
                  change={changes.get(t.theme_id)}
                  week={week}
                  defaultOpen={i === 0}
                />
              ))}
            </section>
          </>
        )
      }
    </Async>
  );
}

function ThemeDetailBody({
  week,
  themeId,
  weeks,
}: {
  week: string;
  themeId: string;
  weeks: Schemas["WeekSpan"][];
}) {
  const detail = useTheme(week, themeId);
  if (detail.isError) {
    const notFound =
      detail.error instanceof ApiError &&
      (detail.error.status === 404 || detail.error.status === 422);
    return notFound ? (
      <Empty title={`No theme ${themeId}`} icon="search_off">
        {themeId} isn't a theme of the {weekLabel(week)} analysis.{" "}
        <Link to={analysisPath(week, "/themes")} className="text-primary hover:underline">
          See all themes
        </Link>
        .
      </Empty>
    ) : (
      <ErrorPanel error={detail.error} onRetry={() => void detail.refetch()} />
    );
  }
  if (!detail.data) return <Loading label="Loading the theme…" lines={6} />;
  const d = detail.data;
  const t = d.theme;
  const spans = new Map(weeks.map((w) => [w.week_id, w]));
  return (
    <>
      <section
        aria-labelledby="theme-heading"
        className={`${panel} p-gutter-lg flex flex-col gap-gutter-lg`}
      >
        <header className="flex items-start justify-between gap-gutter-lg">
          <div className="flex flex-col gap-gutter-xs min-w-0">
            <div className="flex flex-wrap items-center gap-gutter-sm">
              <h2 id="theme-heading" className="font-headline text-headline-lg text-on-surface">
                {t.name}
              </h2>
              <NegChip theme={t} />
              {t.note_rank !== null && <Chip tone="muted">#{t.note_rank} in the weekly note</Chip>}
            </div>
            {t.summary && (
              <p className="font-body text-body-md text-on-surface-variant">{t.summary}</p>
            )}
          </div>
          <span className="font-mono text-mono-sm text-outline shrink-0">{t.theme_id}</span>
        </header>
        <div className="grid grid-cols-4 gap-gutter-lg">
          {[
            ["Reviews", formatCount(t.count)],
            ["Share of processed", t.share === null ? null : formatPercent(t.share)],
            ["Avg rating (processed)", t.avg_rating === null ? null : formatRating(t.avg_rating)],
            ["Negative share", t.neg_share === null ? null : formatPercent(t.neg_share)],
          ].map(([label, value], i) => (
            <div key={label} className={`${inset} p-gutter-md flex flex-col gap-gutter-xs`}>
              <span className="font-label text-label-md text-on-surface-variant">{label}</span>
              {value === null ? (
                <Unavailable
                  reason={t.availability?.[["count", "share", "avg_rating", "neg_share"][i] ?? ""]}
                />
              ) : (
                <span className="font-headline text-headline-lg text-on-surface tabular-nums">
                  {value}
                </span>
              )}
            </div>
          ))}
        </div>
        {d.other_breakdown && (
          <p className="font-body text-body-md text-on-surface-variant tabular-nums">
            Other combines {formatCount(d.other_breakdown.OTHER ?? 0)} reviews about specific issues
            no theme covers and {formatCount(d.other_breakdown.GENERIC ?? 0)} with general praise or
            complaints and no topic.
          </p>
        )}
        <ThemeTerms theme={t} />
      </section>

      <div className="grid grid-cols-12 gap-gutter-xl items-stretch">
        <Panel
          id="theme-sentiment-heading"
          title="Sentiment & Ratings"
          subtitle="Processed reviews of this theme. Click a rating to see its reviews."
          className="col-span-5"
        >
          <SentimentBar counts={d.sentiment} order="negative-first" />
          <DistributionRows
            caption="Star rating distribution"
            rows={[5, 4, 3, 2, 1].map((r) => {
              const n = d.rating_distribution[String(r)] ?? 0;
              return {
                key: String(r),
                label: `${r} ★`,
                value: n,
                figure: formatCount(n),
                tone: ratingTone(r),
                href: explorerPath(week, { themes: [t.theme_id], ratings: [r] }),
                action: "Open them",
              };
            })}
          />
        </Panel>
        <Panel
          id="theme-weekly-heading"
          title="Weekly Volume"
          subtitle="Reviews of this theme per week, and their share of the week's processed reviews"
          className="col-span-7"
        >
          <BarChart
            label={`${t.name}: reviews per week`}
            valueLabel="Reviews"
            color={TONE_HEX[negShareTone(t.neg_share)]}
            bars={d.weekly.map((w) => {
              const span = spans.get(w.week_id);
              return {
                key: w.week_id,
                label: weekLabel(w.week_id),
                value: w.count,
                note:
                  w.share === null
                    ? "share not available"
                    : `${formatPercent(w.share)} of the week${span ? ` (${formatDateRange(span.start_date, span.end_date)})` : ""}`,
                href: explorerPath(week, { themes: [t.theme_id], weeks: [w.week_id] }),
              };
            })}
          />
        </Panel>
      </div>

      <section
        aria-labelledby="examples-heading"
        className="grid grid-cols-2 gap-gutter-xl items-start"
      >
        <h2 id="examples-heading" className="sr-only">
          Example reviews
        </h2>
        {(
          [
            ["Negative examples", d.negative_examples, "negative"],
            ["Positive examples", d.positive_examples, "positive"],
          ] as const
        ).map(([title, items, tone]) => (
          <div key={title} className={`${panel} p-gutter-lg flex flex-col gap-gutter-md`}>
            <h3 className="flex items-center gap-gutter-sm font-headline text-headline-md text-on-surface">
              <span className={`w-2.5 h-2.5 rounded-full ${BG[tone]}`} aria-hidden="true" />
              {title}
            </h3>
            {items.length ? (
              items.map((r) => (
                <ReviewCard key={r.review_id} review={r} runWeek={week} showTheme={false} />
              ))
            ) : (
              <p className="font-body text-body-md text-outline">No {tone} review in this theme.</p>
            )}
          </div>
        ))}
      </section>

      <ReviewExplorer
        week={week}
        filters={{ ...NO_FILTERS, themes: [t.theme_id] }}
        title={`All ${formatCount(t.count)} reviews of ${t.name}`}
        actions={
          <MoreLink to={explorerPath(week, { themes: [t.theme_id] })}>
            Filter in Review Analytics
          </MoreLink>
        }
      />
    </>
  );
}

export function ThemesPage() {
  const { themeId } = useParams();
  if (themeId) {
    return (
      <AnalysisPage
        title="Theme detail"
        description={(a) => (
          <Link
            to={analysisPath(a.run_week, "/themes")}
            className="inline-flex items-center gap-gutter-xs text-primary hover:underline"
          >
            <Icon name="arrow_back" className="text-[16px]" />
            All themes of the {weekLabel(a.run_week)} analysis
          </Link>
        )}
      >
        {(a) => <ThemeDetailBody week={a.run_week} themeId={themeId} weeks={a.weeks} />}
      </AnalysisPage>
    );
  }
  return (
    <AnalysisPage
      title="Themes & Insights"
      description={(a) =>
        `The recurring themes across ${formatCount(a.key_metrics.processed)} processed reviews, with sentiment, weekly trend and verbatim customer evidence.`
      }
    >
      {(a) => <ThemeList week={a.run_week} />}
    </AnalysisPage>
  );
}
