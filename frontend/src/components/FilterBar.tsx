import type { Schemas } from "../api/client";
import { hasFilters, type Sentiment, SENTIMENTS } from "../lib/filters";
import { formatDate, weekLabel } from "../lib/format";
import { useFilters } from "../lib/useFilters";

const MULTI = "__multi";
const control =
  "bg-surface-container-low border border-outline-variant rounded px-gutter-md py-gutter-sm font-body text-body-md text-on-surface focus:border-primary";

function Select({
  label,
  allLabel,
  values,
  options,
  onChange,
}: {
  label: string;
  allLabel: string;
  values: string[];
  options: { value: string; label: string }[];
  onChange: (values: string[]) => void;
}) {
  // the API takes several values per filter; this control picks one (a link may carry more)
  const value = values.length === 0 ? "" : values.length === 1 ? values[0] : MULTI;
  return (
    <select
      aria-label={label}
      className={control}
      value={value}
      onChange={(e) => {
        if (e.target.value !== MULTI) onChange(e.target.value ? [e.target.value] : []);
      }}
    >
      <option value="">{allLabel}</option>
      {values.length > 1 && (
        <option value={MULTI} disabled>
          {values.length} selected
        </option>
      )}
      {options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  );
}

const SENTIMENT_LABELS: Record<Sentiment, string> = {
  positive: "Positive",
  neutral: "Neutral",
  negative: "Negative",
};

/**
 * Week (or date range), rating, theme and sentiment filters for one analysis, bound to the
 * URL. Options come from the analysis itself: its weeks and its themes.
 */
export function FilterBar({
  weeks,
  themes,
}: {
  weeks: Schemas["WeekSpan"][];
  themes: Schemas["ThemeInfo"][];
}) {
  const { filters, updateFilters: update, reset } = useFilters();
  const first = weeks[0]?.start_date;
  const last = weeks[weeks.length - 1]?.end_date;

  return (
    <div role="group" aria-label="Filters" className="flex flex-wrap items-center gap-gutter-md">
      <Select
        label="Filter by week"
        allLabel={`All ${weeks.length} weeks`}
        values={filters.weeks}
        options={[...weeks].reverse().map((w) => ({
          value: w.week_id,
          label: `${weekLabel(w.week_id)} · ${formatDate(w.start_date, { year: false })} – ${formatDate(w.end_date, { year: false })}`,
        }))}
        onChange={(v) => update({ weeks: v, from: null, to: null })}
      />
      <div className="flex items-center gap-gutter-xs">
        <input
          type="date"
          aria-label="From date"
          className={control}
          min={first}
          max={filters.to ?? last}
          value={filters.from ?? ""}
          onChange={(e) => update({ weeks: [], from: e.target.value || null })}
        />
        <span className="font-label text-label-md text-outline" aria-hidden="true">
          –
        </span>
        <input
          type="date"
          aria-label="To date"
          className={control}
          min={filters.from ?? first}
          max={last}
          value={filters.to ?? ""}
          onChange={(e) => update({ weeks: [], to: e.target.value || null })}
        />
      </div>
      <Select
        label="Filter by star rating"
        allLabel="All ratings (1–5 ★)"
        values={filters.ratings.map(String)}
        options={[5, 4, 3, 2, 1].map((r) => ({ value: String(r), label: `${r} ★ only` }))}
        onChange={(v) => update({ ratings: v.map(Number) })}
      />
      <Select
        label="Filter by theme"
        allLabel="All themes"
        values={filters.themes}
        options={themes.map((t) => ({ value: t.theme_id, label: t.name }))}
        onChange={(v) => update({ themes: v })}
      />
      <Select
        label="Filter by sentiment"
        allLabel="All sentiments"
        values={filters.sentiments}
        options={SENTIMENTS.map((s) => ({ value: s, label: SENTIMENT_LABELS[s] }))}
        onChange={(v) => update({ sentiments: v as Sentiment[] })}
      />
      <button
        type="button"
        onClick={reset}
        disabled={!hasFilters(filters)}
        className="px-gutter-md py-gutter-xs rounded bg-surface-container-high border border-outline-variant font-label text-label-md text-on-surface hover:bg-surface-container-highest disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors duration-state-change"
      >
        Reset filters
      </button>
    </div>
  );
}
