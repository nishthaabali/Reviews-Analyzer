/**
 * Overview (implementation-plan.md F2), from the export's Overview screen. Everything comes
 * from `GET /analyses/{week}/overview`; nothing is computed here.
 *
 * Changed from the export (DESIGN_MAP.md): both averages in the rating card (D6); exclusion
 * reasons instead of "spam or empty"; Other listed under the five themes (D10); counts instead
 * of percentages the API doesn't give; the owner team instead of a "priority" the API doesn't
 * have; plus the analysis status and the weekly note.
 */
import { type ReactNode, useState } from "react";
import { Link } from "react-router";

import type { Schemas } from "../api/client";
import { useOverview } from "../api/queries";
import { Async } from "../components/Async";
import { SentimentBar } from "../components/charts/SentimentBar";
import { VolumeChart } from "../components/charts/VolumeChart";
import { Icon, type IconName } from "../components/Icon";
import { ReviewCard } from "../components/ReviewCard";
import { Chip, inset, MoreLink, Panel, panel, primaryButton, Swatch } from "../components/ui";
import { Unavailable } from "../components/Unavailable";
import {
  exclusionLabel,
  formatAvg,
  formatCount,
  formatDateRange,
  formatInstant,
  formatPercent,
  formatPoints,
  formatRating,
  formatStars,
  weekLabel,
} from "../lib/format";
import { explorerPath } from "../lib/links";
import { BG, changeTone, negShareTone, TEXT } from "../lib/tone";
import { analysisPath, useSelection } from "../shell/selection";
import { StatusPanel } from "../shell/StatusPanel";
import { AnalysisPage } from "./AnalysisPage";

type Overview = Schemas["Overview"];
type ThemeChange = Schemas["ThemeChange"];

function KpiCard({
  title,
  icon,
  iconClass,
  children,
}: {
  title: string;
  icon: IconName;
  iconClass: string;
  children: ReactNode;
}) {
  return (
    <article className={`h-full ${panel} p-gutter-lg flex flex-col justify-between gap-gutter-sm`}>
      <header className="flex items-center justify-between gap-gutter-sm">
        <h3 className="font-label text-label-md text-on-surface-variant">{title}</h3>
        <Icon name={icon} className={`text-[18px] ${iconClass}`} />
      </header>
      <div>{children}</div>
    </article>
  );
}

const big = "font-headline text-display-sm text-on-surface tabular-nums";
const sub = "font-body text-body-sm text-outline mt-gutter-xs tabular-nums";

function KeyMetrics({ o }: { o: Overview }) {
  const a = o.analysis;
  const k = a.key_metrics;
  const avail = k.availability ?? {};
  const reasons = Object.entries(o.metrics.exclusion_reasons ?? {})
    .filter(([, n]) => n > 0)
    .sort((x, y) => y[1] - x[1]);
  const first = a.weeks[0]?.week_id;
  const last = a.weeks[a.weeks.length - 1]?.week_id;
  return (
    <section aria-labelledby="summary-heading" className="flex flex-col gap-gutter-md">
      <h2 id="summary-heading" className="sr-only">
        Analysis summary
      </h2>
      <div className="grid grid-cols-5 gap-gutter-lg items-stretch">
        <KpiCard title="Analysis Period" icon="calendar_today" iconClass="text-primary">
          <p className="font-headline text-headline-lg text-on-surface tabular-nums">
            {a.window.weeks} Weeks
          </p>
          <p className="font-mono text-mono-sm text-outline mt-gutter-xs tabular-nums">
            {formatDateRange(a.window.start, a.window.end)}
          </p>
          {first && last && (
            <p className="font-mono text-mono-sm text-outline tabular-nums">
              {weekLabel(first)} – {weekLabel(last)}
            </p>
          )}
        </KpiCard>
        <KpiCard title="Reviews Collected" icon="download" iconClass="text-secondary">
          {k.collected === null ? (
            <Unavailable reason={avail.collected} />
          ) : (
            <p className={big}>{formatCount(k.collected)}</p>
          )}
          <p className={sub}>Every review in the window</p>
        </KpiCard>
        <KpiCard title="Reviews Processed" icon="fact_check" iconClass="text-positive">
          <p className={big}>{formatCount(k.processed)}</p>
          <p className="font-body text-body-sm text-positive mt-gutter-xs">
            English, 9+ words, PII-scrubbed
          </p>
        </KpiCard>
        <KpiCard title="Avg Processed Rating" icon="star_fill" iconClass="text-neutral-sentiment">
          {k.avg_rating === null ? (
            <Unavailable reason={avail.avg_rating} />
          ) : (
            <div className="flex items-baseline gap-gutter-xs">
              <p className={big}>{formatRating(k.avg_rating)}</p>
              <span className="font-body text-body-md text-outline tabular-nums">/ 5.0</span>
            </div>
          )}
          <p className={sub}>Processed reviews only ({formatCount(k.rated_count)})</p>
          <p className="font-body text-body-sm text-on-surface-variant tabular-nums">
            All collected ratings:{" "}
            {k.collected_avg_rating === null ? (
              <Unavailable reason={avail.collected_avg_rating} />
            ) : (
              <span className="text-on-surface">{formatAvg(k.collected_avg_rating)}</span>
            )}
          </p>
        </KpiCard>
        <KpiCard title="Reviews Excluded" icon="filter_alt_off" iconClass="text-outline">
          {k.excluded === null ? (
            <Unavailable reason={avail.excluded} />
          ) : (
            <p className="font-headline text-display-sm text-on-surface-variant tabular-nums">
              {formatCount(k.excluded)}
            </p>
          )}
          <p
            className={sub}
            title={reasons.map(([r, n]) => `${exclusionLabel(r)}: ${formatCount(n)}`).join("\n")}
          >
            {reasons.length
              ? reasons
                  .slice(0, 2)
                  .map(([r, n]) => `${formatCount(n)} ${exclusionLabel(r)}`)
                  .join(" · ") + (reasons.length > 2 ? ` · ${reasons.length - 2} more reasons` : "")
              : "No exclusions"}
          </p>
        </KpiCard>
      </div>
    </section>
  );
}

/** "+0.4 pts WoW", coloured only when the API calls the change significant. */
export function WowChange({
  change,
  negShare,
}: {
  change: ThemeChange | undefined;
  negShare: number | null;
}) {
  if (!change) return null;
  if (change.share_change === null) {
    return <Unavailable reason={change.reason} />;
  }
  const tone = changeTone(change.share_change, change.significant, negShare);
  const note =
    change.significant === null
      ? "Not enough data to call this change significant"
      : change.significant
        ? "Significant change"
        : "Not a significant change";
  return (
    <span className={`font-mono text-mono-sm tabular-nums ${TEXT[tone]}`} title={note}>
      {formatPoints(change.share_change)} WoW
      <span className="sr-only">. {note}</span>
    </span>
  );
}

function ThemeList({ o, week }: { o: Overview; week: string }) {
  const changes = new Map((o.weekly.wow?.changes ?? []).map((c) => [c.theme_id, c]));
  const named = o.themes.filter((t) => !t.is_other);
  const other = o.themes.find((t) => t.is_other);
  const breakdown = o.metrics.other_breakdown;
  const wow = o.weekly.wow;
  return (
    <Panel
      id="themes-heading"
      title={`Top ${named.length} Themes`}
      subtitle={
        <>
          Ranked share of {formatCount(o.metrics.processed)} processed reviews
          {wow && ` · WoW is ${weekLabel(wow.week_id)} vs ${weekLabel(wow.previous_week_id)}`}
        </>
      }
      action={<MoreLink to={analysisPath(week, "/themes")}>Explore all</MoreLink>}
      className="col-span-5"
    >
      <div className="flex flex-col gap-gutter-sm">
        {[...named, ...(other ? [other] : [])].map((t, i) => {
          const tone = negShareTone(t.neg_share);
          return (
            <Link
              key={t.theme_id}
              to={analysisPath(week, `/themes/${t.theme_id}`)}
              className={`${inset} p-gutter-md hover:border-outline transition-colors duration-state-change flex flex-col gap-gutter-xs`}
            >
              <div className="flex items-center justify-between gap-gutter-sm">
                <div className="flex items-center gap-gutter-sm min-w-0">
                  <span className="font-mono text-mono-sm text-outline tabular-nums">
                    {t.is_other ? "—" : `#${i + 1}`}
                  </span>
                  <span className="font-title text-title-md text-on-surface">{t.name}</span>
                </div>
                <div className="flex items-center gap-gutter-sm shrink-0">
                  <WowChange change={changes.get(t.theme_id)} negShare={t.neg_share} />
                  {t.neg_share === null ? (
                    <Unavailable reason={t.availability?.neg_share} />
                  ) : (
                    <Chip tone={tone} dot>
                      {formatPercent(t.neg_share, 0)} negative
                    </Chip>
                  )}
                </div>
              </div>
              {t.summary && (
                <p className="font-body text-body-sm text-on-surface-variant line-clamp-2">
                  {t.summary}
                </p>
              )}
              {t.is_other && breakdown && (
                <p className="font-body text-body-sm text-outline tabular-nums">
                  {formatCount(breakdown.OTHER ?? 0)} specific issues no theme covers ·{" "}
                  {formatCount(breakdown.GENERIC ?? 0)} general praise or complaints
                </p>
              )}
              <div className="flex items-center justify-between gap-gutter-md mt-gutter-xs">
                <div className="flex-1 h-1.5 bg-surface-container-highest rounded-full overflow-hidden">
                  <div
                    className={`h-full rounded-full ${BG[tone]}`}
                    style={{ width: `${(t.share ?? 0) * 100}%` }}
                  />
                </div>
                <span className="font-mono text-mono-sm text-on-surface tabular-nums shrink-0">
                  {formatCount(t.count)}
                  {t.share !== null && ` (${formatPercent(t.share)})`}
                </span>
              </div>
            </Link>
          );
        })}
      </div>
    </Panel>
  );
}

function WeeklySnapshot({ o, week }: { o: Overview; week: string }) {
  const m = o.metrics;
  return (
    <Panel
      id="weekly-heading"
      title="Weekly Performance Snapshot"
      subtitle={`${o.weekly.weeks.length}-week volume (collected vs. processed) and processed avg rating`}
      action={<MoreLink to={analysisPath(week, "/trends")}>Weekly breakdown</MoreLink>}
      className="col-span-7"
    >
      <div className="flex flex-wrap items-center gap-gutter-xl">
        <Swatch className="bg-surface-container-highest border border-outline" label="Collected" />
        <Swatch className="bg-primary-container" label="Processed" />
        <span className="flex items-center gap-gutter-xs">
          <span className="w-4 h-0.5 bg-neutral-sentiment" aria-hidden="true" />
          <span className="font-label text-label-sm text-on-surface-variant">
            Avg Rating (Processed)
          </span>
        </span>
        <span className="ml-auto font-label text-label-sm text-outline">
          Click a week to see its reviews
        </span>
      </div>
      <VolumeChart
        label={`Reviews collected and processed, and processed average rating, for each of the ${o.weekly.weeks.length} weeks`}
        points={o.weekly.weeks.map((w) => ({
          week_id: w.week_id,
          collected: w.collected,
          processed: w.processed,
          avg_rating: w.avg_rating,
          availability: w.availability,
          href: explorerPath(week, { weeks: [w.week_id] }),
        }))}
      />
      <div className="flex flex-col gap-gutter-xs">
        <div className="flex items-center justify-between">
          <span className="font-label text-label-md text-on-surface-variant">
            {o.weekly.weeks.length}-Week Sentiment Distribution (Processed Reviews)
          </span>
          <span className="font-mono text-mono-sm text-outline tabular-nums">
            n = {formatCount(m.processed)}
          </span>
        </div>
        <SentimentBar counts={m.sentiment_distribution} />
      </div>
    </Panel>
  );
}

function FeaturedColumn({
  kind,
  items,
  week,
}: {
  kind: "best" | "worst";
  items: Schemas["FeaturedReview"][];
  week: string;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? items : items.slice(0, 2);
  const id = `featured-${kind}-heading`;
  return (
    <section
      aria-labelledby={id}
      className={`col-span-6 ${panel} p-gutter-lg flex flex-col gap-gutter-md`}
    >
      <header className="flex items-center justify-between gap-gutter-md">
        <div className="flex items-center gap-gutter-sm">
          <span
            className={`w-2.5 h-2.5 rounded-full ${kind === "best" ? "bg-positive" : "bg-negative"}`}
            aria-hidden="true"
          />
          <h3 id={id} className="font-headline text-headline-md text-on-surface">
            {kind === "best" ? "Best Reviews" : "Worst Reviews"}
          </h3>
        </div>
        <span className="font-label text-label-sm text-outline">Verbatim, most helpful first</span>
      </header>
      {items.length === 0 ? (
        <p className="font-body text-body-md text-outline">
          No review met the selection rules for this analysis.
        </p>
      ) : (
        <div className="flex flex-col gap-gutter-md">
          {shown.map((f) => (
            <ReviewCard key={f.review.review_id} review={f.review} runWeek={week} />
          ))}
        </div>
      )}
      {items.length > 2 && (
        <button
          type="button"
          onClick={() => setAll(!all)}
          aria-expanded={all}
          className="self-start font-label text-label-md text-primary hover:underline cursor-pointer print:hidden"
        >
          {all ? "Show fewer" : `Show ${items.length - 2} more`}
        </button>
      )}
    </section>
  );
}

export function ActionCard({ action: a, week }: { action: Schemas["ActionPoint"]; week: string }) {
  const e = a.evidence;
  return (
    <article className={`h-full ${inset} p-gutter-md flex flex-col justify-between gap-gutter-sm`}>
      <div className="flex flex-col gap-gutter-xs">
        <div className="flex items-center justify-between gap-gutter-sm">
          <Chip tone="muted">
            #{a.position}
            {a.owner_team && ` · ${a.owner_team}`}
          </Chip>
          {e?.theme_name && (
            <span className="font-mono text-mono-sm text-outline truncate">{e.theme_name}</span>
          )}
        </div>
        <h3 className="font-headline text-headline-sm text-on-surface mt-gutter-xs">{a.title}</h3>
        {a.description && (
          <p className="font-body text-body-sm text-on-surface-variant text-pretty">
            {a.description}
          </p>
        )}
      </div>
      {e && (
        <div className="flex flex-col gap-gutter-xs border-t border-outline-variant pt-gutter-sm">
          <p className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
            {formatCount(e.count)} reviews
            {e.share !== null && ` · ${formatPercent(e.share)}`}
            {e.neg_share !== null && ` · ${formatPercent(e.neg_share)} negative`}
            {e.avg_rating !== null && ` · avg ${formatAvg(e.avg_rating)}`}
          </p>
          {typeof e.quote?.text === "string" && (
            <blockquote className="font-body text-body-sm text-on-surface italic text-pretty">
              “{e.quote.text}”
              {typeof e.quote.rating === "number" && (
                <span className="not-italic font-mono text-mono-sm text-outline">
                  {" "}
                  · {formatStars(e.quote.rating)}
                </span>
              )}
            </blockquote>
          )}
          <Link
            to={explorerPath(week, { themes: [e.theme_id] }, { sort: "helpful" })}
            className="self-start font-label text-label-sm text-primary hover:underline print:hidden"
          >
            View the {formatCount(e.count)} reviews
          </Link>
        </div>
      )}
    </article>
  );
}

function NoteCard({ o, week }: { o: Overview; week: string }) {
  const { note, doc } = o.report;
  return (
    <Panel
      id="note-heading"
      title="Weekly note"
      subtitle={note ? `Written ${formatInstant(note.created_at)}` : undefined}
      action={<MoreLink to={analysisPath(week, "/reports")}>Reports &amp; exports</MoreLink>}
      className="col-span-7"
    >
      {note ? (
        <div className="flex flex-col gap-gutter-md">
          <div className="flex flex-col gap-gutter-xs">
            <h3 className="font-title text-title-md text-on-surface">{note.title}</h3>
            <p className="font-mono text-mono-sm text-outline">{note.period}</p>
          </div>
          <p className="font-body text-body-md text-on-surface text-pretty">{note.summary_line}</p>
          {note.themes.length > 0 && (
            <ol className="font-body text-body-md text-on-surface-variant list-decimal list-inside">
              {note.themes.map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ol>
          )}
        </div>
      ) : (
        <p className="font-body text-body-md text-outline">
          The weekly note isn't available for this analysis.
        </p>
      )}
      <div className="flex items-center gap-gutter-md print:hidden">
        {doc.status === "generated" && doc.url ? (
          <a href={doc.url} target="_blank" rel="noopener noreferrer" className={primaryButton}>
            <Icon name="open_in_new" className="text-[16px]" />
            Open Google Doc
          </a>
        ) : (
          <span className="font-label text-label-md text-outline">
            {doc.status === "pending" ? "Google Doc being delivered" : "Doc not available yet"}
          </span>
        )}
      </div>
    </Panel>
  );
}

function OverviewBody({ week }: { week: string }) {
  const overview = useOverview(week);
  const { status } = useSelection();
  return (
    <Async query={overview} label="Loading the overview…" lines={6}>
      {(o) => (
        <>
          <KeyMetrics o={o} />
          <div className="grid grid-cols-12 gap-gutter-xl items-start">
            <ThemeList o={o} week={week} />
            <WeeklySnapshot o={o} week={week} />
          </div>
          <section
            aria-labelledby="feedback-heading"
            className="grid grid-cols-12 gap-gutter-xl items-start"
          >
            <h2 id="feedback-heading" className="sr-only">
              Featured customer feedback
            </h2>
            <FeaturedColumn kind="best" items={o.featured.best} week={week} />
            <FeaturedColumn kind="worst" items={o.featured.worst} week={week} />
          </section>
          <Panel
            id="recommendations-heading"
            title="Key Recommendations"
            subtitle={`The note's ${o.actions.length} action points, with the evidence behind each`}
          >
            {o.actions.length ? (
              <div className="grid grid-cols-3 gap-gutter-lg items-stretch">
                {o.actions.map((a) => (
                  <ActionCard key={a.position} action={a} week={week} />
                ))}
              </div>
            ) : (
              <p className="font-body text-body-md text-outline">
                The note has no action points for this analysis.
              </p>
            )}
          </Panel>
          <div className="grid grid-cols-12 gap-gutter-xl items-stretch">
            <NoteCard o={o} week={week} />
            <div className="col-span-5 flex flex-col">
              {status.data && <StatusPanel status={status.data} />}
            </div>
          </div>
        </>
      )}
    </Async>
  );
}

export function OverviewPage() {
  return (
    <AnalysisPage
      title="Overview"
      description={(a) =>
        `Executive summary of ${a.product.name ?? "the app"} customer feedback across ${a.window.weeks} consecutive weeks.`
      }
      action={(a) => (
        <MoreLink to={analysisPath(a.run_week, "/reports")} icon="arrow_forward">
          View Latest Report
        </MoreLink>
      )}
    >
      {(a) => <OverviewBody week={a.run_week} />}
    </AnalysisPage>
  );
}
